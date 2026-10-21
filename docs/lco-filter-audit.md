# LCO filter audit — 2026-10-21 UTC

The audit compared the current public imaging filter inventory for QHY600,
Sinistro and MuSCAT with the pinned EXOTIC 4.3.1 definitions, the LCO filter
specifications and MuSCAT release notes. The inventory snapshot is checked in at
`services/worker/tests/fixtures/lco-filter-inventory.json`.

The live check classified 24 distinct filter/optical-element identifiers:
20 have automatic passband defaults and four require review. This is a dated
inventory audit; it does not certify arbitrary user-installed filters or every
historical instrument configuration.

## Adopted model passbands

| Archive identifier | Reduction filter | FWHM bounds (nm) | Basis |
| --- | --- | --- | --- |
| `B` | Johnson B | 391.6–480.6 | EXOTIC standard |
| `V` | Johnson V | 502.8–586.8 | EXOTIC standard |
| `R` | Cousins R | 561.7–719.7 | EXOTIC standard |
| `I` | Cousins I | 721–875 | EXOTIC standard |
| `up` | Sloan u | 321.8–386.8 | EXOTIC standard |
| `gp` | Sloan g | 402.5–551.5 | EXOTIC standard |
| `rp` | Sloan r | 553.1–693.1 | EXOTIC standard |
| `ip` | Sloan i | 697.5–827.5 | EXOTIC standard |
| `zs` | PanSTARRS z-short | 826–920 | EXOTIC standard |
| `Y` | PanSTARRS Y | 946.4–1054.4 | EXOTIC standard |
| `w` | PanSTARRS w | 404.2–845.8 | EXOTIC standard |
| `Astrodon-Exo` | Astrodon ExoPlanet-BB | 500–1000 | EXOTIC standard |
| `U` | LCO Bessell U | 325–375 | LCO nominal specification |
| `H-Alpha` | LCO QHY H-alpha | 654.25–660.75 | LCO nominal specification |
| `OIII` | LCO QHY OIII | 498.25–504.75 | LCO nominal specification |
| `SII` | LCO QHY SII | 671.25–677.75 | LCO nominal specification |
| `g_narrow` | MuSCAT g channel only | 489.5–540.5 | LCO release notes |
| `Na_D` | MuSCAT r channel only | 586–592.2 | LCO release notes |
| `i_narrow` | MuSCAT i channel only | 776–808 | LCO release notes |
| `z_narrow` | MuSCAT zs channel only | 846.5–889.5 | LCO release notes |

Standard rows use EXOTIC's registered LCO aliases and nominal model ranges.
These are not measured transmission curves for each individual physical filter.
LCO's rounded summary table and downloadable curves differ for some bands; the
application retains the pinned library's explicit LCO standard definitions.
The custom LCO U profile uses the published nominal center/width because the
library does not register an LCO Bessell U alias. It is passed to EXOTIC as a
custom range rather than silently becoming Johnson U.

LCO describes Astrodon-Exo as a 500 nm redpass; EXOTIC's CBB model adopts
500–1000 nm. This is a library approximation, not a detector-specific red cutoff.
An explicitly reviewed custom range is preserved at the EXOTIC boundary.

## Instrument and ambiguity checks

- QHY H-alpha, OIII and SII defaults require a documented QHY camera and telescope.
  The same labels on older Spectral instruments do not inherit QHY widths.
- The four MuSCAT narrowband defaults require a matching site, telescope, camera
  and channel. The tests cover all eight current camera IDs.
- MuSCAT `gp*diffuser`, `rp*diffuser`, `ip*diffuser` and `zs*diffuser` retain the
  original archive identity and use their documented broadband passbands.
  The historical OGG ep01 z-short camera is recognized for filter identity only.
- `opaque`, `150um-Pinhole`, `400um-Pinhole` and Sinistro `CN` have no verified
  photometric profile in this catalog. Their bounds remain empty and the form
  marks them for review. Pinhole and opaque elements are not photometric filters.
- Lowercase `v` is distinct from Johnson V. Legacy `zp`, compound filters and
  unknown identifiers require instrument-specific measured bounds. No similar
  standard name is substituted automatically.

## Verified paths and corrections

The audit found missing B/R/I/Astrodon mappings, absent standard-band wavelength
fields, unsupported QHY narrowbands, stale browser drafts, and rejection of
historical diffuser filter identifiers. The shared catalog/resolver now supplies
these defaults to review and the camera-specific report/refit checks.

Cached reviews refresh in memory without rewriting original FITS or review files.
Saved browser drafts migrate only aliases supplied by that observation's FITS
profile. Explicit user ranges and different chosen filters remain intact. The
form displays standard-band ranges, fills them when switching standard bands,
and preserves measured bounds when renaming a custom filter.

A second issue was that EXOTIC's standard/alias matcher replaces supplied custom
bounds. The initialization now uses `Custom` whenever an explicit range differs
from the selected canonical standard, while preserving the original filter name
in selection, observing setup and notes. Regression tests execute the pinned
CLI's actual filter helpers, with limb-darkening network work disabled, for all
20 adopted profiles and explicit alias-collision cases. They assert the final
range that reaches limb darkening, not just the form's displayed values.

Custom bounds outside EXOTIC's supported 200–4000 nm range, missing pairs and
reversed ranges are rejected before reduction. The dropdown excludes the pinned
library's reversed Stromgren Hbn entry. Camera-specific narrowband report checks
reject mismatches before automatic submission and offer a saved-photometry refit;
reviewed custom broadband results are not forced back to a nominal profile.
Completed results are not silently rewritten or reduced again.

## Reproduce

```sh
python3 scripts/audit-lco-filters.py          # live public inventory; read-only
python3 scripts/audit-lco-filters.py --offline
PYTHONPATH=services/worker python3 -m unittest discover -s services/worker/tests
PYTHONPATH=services/submission python3 -m unittest discover -s services/submission/tests
npm run check
```

The live inventory command exits unsuccessfully if a new provider identifier
has neither a supported profile nor an explicit review classification.

## Sources

- [LCO public instrument/filter inventory](https://observe.lco.global/api/instruments/)
- [EXOTIC 4.3.1 filter definitions and LCO aliases](https://github.com/rzellem/EXOTIC/blob/9fcaed9e64f95a541aef374ec4aca575845a3158/exotic/api/filters.py)
- [LCO nominal filter specifications and transmission downloads](https://lco.global/observatory/instruments/filters/)
- [LCO QHY instrument and filter documentation](https://lco.global/observatory/instruments/qhy600-delta-rho-350/)
- [MuSCAT overview](https://lco.global/observatory/instruments/muscat/)
- [MuSCAT3 release notes, section on filter/diffuser FITS identifiers](https://lco.global/documents/1373/MuSCAT3_Release_Notes.v.1.3.pdf)
- [MuSCAT4 release notes, channel/filter table](https://lco.global/documents/2439/MuSCAT4_Release_Notes_20240129.pdf)
