# Local plate-solving benchmark

Measured on October 15, 2026 with real public FITS images, using the worker's actual adapters. Automatic mode and local Astrometry.net each solved **15/15 runs**: five images, three repetitions each. No images were uploaded and the public Astrometry.net queue was **not timed**.

| Real image | Dimensions | Local Astrometry.net median | Automatic median | Automatic engine |
| --- | --- | ---: | ---: | --- |
| EXOTIC HAT-P-32, early exposure | 650 × 500 | 2.165 s | 2.186 s | Local Astrometry.net |
| EXOTIC HAT-P-32, middle exposure | 650 × 500 | 2.007 s | 2.223 s | Local Astrometry.net |
| EXOTIC HAT-P-32, late exposure | 650 × 500 | 1.686 s | 1.905 s | Local Astrometry.net |
| DSS Horsehead, approximately 0.25° | 891 × 893 | 3.325 s | 4.086 s | Local Astrometry.net |
| DSS field, approximately 1° | 2119 × 2119 | 4.555 s | 1.348 s | ASTAP |

Times include FITS reading, metadata hints, serialization of header-stripped float32 pixels, process startup, extraction, matching, and WCS parsing. They exclude installation/catalog downloads. Run order rotated; normal OS caches remained enabled. The larger DSS field was **3.38× faster** with ASTAP. This does not establish a speedup for every image.

## Coordinates and gates

Each successful solution was compared on a 7 × 7 grid, including the image edges and SIP distortion. Twelve automatic runs on small images returned the same local Astrometry.net WCS; the largest numerical difference was below 0.000001 pixel. The larger DSS field's ASTAP/local disagreement reached **0.691 pixel**.

| Archival reference WCS | Local RMS / maximum error | Automatic RMS / maximum error |
| --- | ---: | ---: |
| Horsehead | 1.150 / 2.078 pixels | 1.150 / 2.078 pixels |
| Larger DSS field | 0.584 / 0.734 pixels | 0.536 / 0.711 pixels |

- **Relative regression gate passed**: no solved baseline image was lost; automatic/local disagreement stayed below the chosen 2-pixel limit. No reference RMS or maximum error increased on the two referenced fields.
- **Absolute reference gate failed**: Horsehead exceeded the unchanged 2-pixel screening limit in both modes. This is not an observed regression, but its cause was not independently verified. The threshold is a benchmark screening choice, not an instrument precision requirement.
- **Speed gate failed**: the strict per-image p95 automatic/local ratio limit was 1.0. Three transit images measured 0.7%, 10.2%, and 13.3% slower. Small frames execute the same local engine; process, OS, and run-order variability are included. Three repeats cannot isolate a systematic slowdown or establish universal improvement.

The three EXOTIC exposures contain pointing/scale metadata but no independent WCS, so they establish success and agreement with the local baseline only. No independent Gaia star-centroid crossmatch was performed. These results support the tested fallback behavior; they do not prove unchanged effectiveness for every upload.

## Optimization and limits

Before the small-image preflight, rejected ASTAP attempts raised transit medians to 3.29–4.47 seconds. Automatic mode now skips ASTAP for image height below 960 when local Astrometry.net is configured, preserving the existing small-image rejection policy. The [archived before-preflight results](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/plate-solving-benchmark-before-preflight.json) retain those measurements.

This was macOS on Apple Silicon: ARM64 Python with x86_64 ASTAP CLI 2026.09.01 and Astrometry.net 0.97 under Rosetta. It used 21 authentic regional D50 tiles and six standard 5204/5205 Gaia/Tycho LITE indexes. The five images cover **three distinct sky fields**, with three exposures from one transit sequence. Production ARM64 Linux latency, all-sky blind coverage, and difficult/color/defocused/private uploads remain unmeasured.

The [archived full JSON report](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/plate-solving-benchmark.json) records individual times, errors, input and dependency SHA256 hashes, source links, index inventory, and gate failures. Public input sources are the [official EXOTIC sample release](https://github.com/rzellem/EXOTIC_sampledata/releases/tag/1.0.0), [Astropy examples](https://learn.astropy.org/tutorials/FITS-images.html), and [DSS](https://archive.stsci.edu/dss/).

To benchmark actual frames locally after installing the worker dependencies and configuring both engines/indexes:

```sh
python scripts/benchmark-plate-solving.py /path/to/frame1.fits /path/to/frame2.fits \
  --repeats 3 --output /tmp/plate-solving-benchmark.json
```

Use `--manifest` for externally verified WCS files and provenance; see the [script's CLI help](../scripts/benchmark-plate-solving.py). The script never uploads images. It returns nonzero for failed gates or incomplete evidence; `--allow-no-reference` permits success/agreement-only gating without establishing absolute accuracy.
