# Automatic asteroid search: helper versus browser

`scripts/benchmark-asteroid-autonomy.py` runs a local copy of the worker's
automatic-search API against the live NOIRLab archive and SkyBoT. One helper
worker slot searches N fields, then a separate server copy offers exactly those
fields to headless Chromium running the website's autopilot and Pyodide worker.
Raw results: [asteroid-autonomy-benchmark.json](asteroid-autonomy-benchmark.json).

## 2026-11-03, Apple M4 Pro (14 cores, 48 GiB), 3 public DECam fields

| Field (night, RA, Dec) | Detections | Tracklets | Pixel analysis, helper | Pixel analysis, browser |
|---|---|---|---|---|
| 2020-10-21, 353.517°, −2.444° | 230 / 230 | 1 known, 1 ambiguous | 5.4 s | 7.8 s |
| 2020-10-22, 351.283°, −6.086° | 74 / 74 | none | 2.7 s | 3.6 s |
| 2020-10-21, 353.206°, −2.608° | 202 / 202 | 1 known, 1 ambiguous | 5.2 s | 8.0 s |

| Median per field | Helper | Browser |
|---|---|---|
| Runtime start | — (per-field child) | 3.0 s |
| Download (8 images and 8 masks via server) | 182 s | 98 s |
| Pixel analysis | 5.2 s | 7.8 s |
| SkyBoT checks | 17.7 s | 17.6 s |
| Whole field | 202 s | 128 s |
| Peak memory | 0.50 GB (child) | 1.25 GB (all Chromium processes) |

- **Results were identical** on every field: the same detection counts and the
  same tracklet classifications from both runtimes.
- **Pixel analysis** in Pyodide took 1.3–1.6× as long as native Python. The
  helper's advantage is parallelism: it runs several slots at once, while a
  browser profile runs one.
- **Downloads dominated** and depend on the archive, not the runtime. The server
  fetches each image from NOIRLab on first request, and the browser run came
  second, probably reading warmer archive caches. Don't read the download or
  whole-field difference as a runtime difference.
- The machine was under unrelated heavy load (load average 70–110), so absolute
  times are pessimistic.

## Running it

```
npm run build:browser
python scripts/benchmark-asteroid-autonomy.py --fields 3 --chrome ''
```

Use a Python environment with the worker requirements plus `playwright`,
`uvicorn`, `psutil` and `brotli`. `--chrome ''` uses Playwright's Chromium
(`python -m playwright install chromium-headless-shell`). `--reuse-native`
reruns only the browser half against the fields already in `--work`.
