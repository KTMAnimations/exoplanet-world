# Exomoon result plots

Result pages use BokehJS, the plotting engine used by Lightkurve's interactive
Kepler/TESS tools. Lightkurve's notebook widgets require a Jupyter server; the
website instead calls Bokeh's supported JavaScript plotting API directly.

- [Lightkurve in ASCL, 1812.013](https://ascl.net/1812.013)
- [Lightkurve interactive tools and Bokeh](https://lightkurve.github.io/lightkurve/tutorials/1-getting-started/interactively-inspecting-data.html)
- [NASA TESS visual-inspection tutorial](https://heasarc.gsfc.nasa.gov/docs/tess/Visual-inspection-Tutorial.html)
- [BokehJS 3.4.1 API](https://docs.bokeh.org/en/3.4.1/docs/user_guide/advanced/bokehjs.html)

The pinned 3.4.1 library is already present in the verified Pyodide distribution.
The public plotting route verifies that wheel's SHA-256 and serves only its two
plotting scripts and license, cached in memory and HTTP caches. It does not
duplicate the package on disk, download a CDN script, or start a scientific worker.

The upper panel shows the stored normalized flux, one-sigma uncertainties and
stored model predictions. The lower panel shares its time axis and shows
(observed minus selected model) × 10⁶ ppm, with the same measurement errors.
Selecting the exomoon model updates both the curve and the residual reference.
No additional smoothing, filtering, detrending or fitting occurs in the viewer.
Stored display bins are labelled as such; original cadence fits remain unchanged.
Timing plots preserve the recorded offsets and uncertainties and identify the
reference ephemeris, including the sector-ephemeris fallback for older results.
Flagged measurements are excluded from the default timing plot, with an explicit
checkbox to include them. Their complete uncertainties and quality reasons stay
in the measurement table. The axis always includes every displayed uncertainty;
it never clips a poor fit to make the plot look more precise.

Plots support pan, box/wheel zoom, hover, reset, PNG export and CSV export with
explicit units. Polling unchanged results preserves zoom; changing transit
disposes the old Bokeh document. Existing measurement tables and evidence export
remain available alongside the canvas plots.

Older measurement results may predate saved plot arrays. Opening one requests
`GET /api/moons/runs/{run}/curves`; a 202 response displays loading and is polled
until ready. Archive errors offer an explicit retry. Recovery uses the original
task's product and companion catalogue, verifies the original FITS checksum and
decoder, evaluates the saved transit/baseline parameters, and checks that each
window has exactly the saved cadence count. No optimizer or survey task runs.
Accepted results and contribution credits remain unchanged. Recovered displays
are identified separately in the evidence export, with source checksum/version.
Unfitted windows show observed flux and the recorded failure reason, without a
model or residual panel.

Derived JSON artifacts share the existing bounded input cache and its TTL,
eviction, file integrity, reservation and transfer-pin rules. Two recoveries may
run concurrently; there is no unbounded queue. Cache reservations prevent repeat
work across concurrent viewers. Evicted plots can be regenerated from MAST;
observations and accepted results are never deleted by this path.

Regression checks:

```sh
runtime/discovery-science-venv/bin/python scripts/test-moons-plot-recovery.py
runtime/discovery-science-venv/bin/python scripts/test-moons-api.py
node --experimental-strip-types --test scripts/test-moons-plots.mjs
runtime/discovery-science-venv/bin/python scripts/test-moons-plots-ui.py
MOONS_UI_URL=https://exoplanet.world runtime/discovery-science-venv/bin/python scripts/test-moons-legacy-ui.py
```

The last check reads the actual five legacy HD 219134 c runs in Chrome, including
6925558e (sector 84), switches all four transits, checks quality filtering and
PNG/CSV exports, and checks the 390-pixel phone layout. It does not contribute
compute or publish results. Browser output lives in `output/playwright/moons-recovery`.
