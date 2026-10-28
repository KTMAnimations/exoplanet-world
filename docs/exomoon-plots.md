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

Plots support pan, box/wheel zoom, hover, reset, PNG export and CSV export with
explicit units. Polling unchanged results preserves zoom; changing transit
disposes the old Bokeh document. Existing measurement tables and evidence export
remain available alongside the canvas plots.
