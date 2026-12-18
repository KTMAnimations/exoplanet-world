# Architecture

Exoplanet World separates account and job orchestration from scientific computation and authenticated third-party submission.

```mermaid
flowchart LR
    U[Participant] --> W[Next.js workspace]
    W --> D[(Postgres)]
    W --> O[(Private upload and artifact storage)]
    W --> X[EXOTIC worker]
    X --> O
    W --> A[AAVSO token API]
    W --> S[Private submission service]
    S --> E[AAVSO Auth0 and Exosite]
```

## Web and persistence

The Next.js server owns AAVSO-authenticated sessions, upload streaming, job ownership, worker synchronization, private artifact delivery, and AAVSO profile verification. Postgres stores users, canonical AAVSO observer-code mappings, sessions, job status, metadata, and artifact manifests. ZIPs and generated files remain in shared private storage; no scientific result is synthesized in the interface.

The public organization homepage is at `/`. The dashboard uses `/observations`, `/observations/new`, `/observations/[id]`, `/gallery`, and `/settings`. A shared layout retains account, upload, and submission state while Next.js links create browser history entries. The URL selects the current observation, including after refresh or sign-in, and owner-checked API requests load its durable record. Frame exclusions and review drafts remain scoped to the observation and revision in browser storage. Settings links for Astrometry.net use `/settings#astrometry-settings`.

New reductions start at the NASA request card; the optional public archive lives
at `/observations/new/archive`. It can import a selected recent night directly from the official
MicroObservatory directory. The worker downloads original science FITS and
matching dark candidates into private work storage, preserves per-file provenance,
and passes the ZIP through the existing review pipeline. See
[MicroObservatory imports](microobservatory-import.md) for grouping, limits and retries.

The same archive screen offers public LCO BANZAI imaging sequences, with planet
and observing-night date searches. See [LCO imports](lco-import.md). Its original
fpacked FITS remain intact; review and reduction use the science extension and
LCO's recorded calibration and bad-pixel mask. Personal bad-data flags and current
AAVSO duplicate checks apply to both archives.

Search indexing uses `https://exoplanet.world` as the preferred origin. The `www` host and `/` permanently redirect to their preferred destinations. Public `/observations` and `/gallery` pages declare their own canonical URLs, excluding tracking parameters, and are the only sitemap entries. Settings, new reductions, and individual private observations declare `noindex`; robots.txt permits crawling so search engines can read those directives and discover the sitemap.

One contribution has two projections:

- **My observations:** the signed-in AAVSO account’s uploads, progress, real artifacts, and submission state. The Submitted tab filters that account’s jobs; it does not use the public Gallery.
- **Gallery:** verified public records with target metadata and AAVSO observer codes. Names, emails, tokens, and account details are excluded.

The existing HATS-43 b record is labeled **Imported from AAVSO** because contribution `18518` predates Exoplanet World. Its attachments are read from AAVSO's archive; a missing original fitted graph is linked to AAVSO, not recreated. Website submissions require a real receipt, and attribution comes from the submitted report rather than the user's current profile. Public report downloads retain scientific data and observer codes but omit contact/name/free-text headers. Original private files remain unchanged. Records are not hidden merely for lacking the older checkout's protocol manifest.

## Worker

Each job has a dedicated directory. Upload inspection validates ZIP paths and expansion limits, reads FITS metadata, and lists the science frames in observation-time order. It does not select stars. The interface first opens the separate **Exclude frames** tab with the first frame selected and its image visible beside the frame list (above it on mobile). Clicking anywhere on a frame card opens its preview, except the separate inclusion checkbox: checked means included, and unchecking excludes it. Selected cards have a green left bar; flagged cards keep their red background and warning text. The list has filters for all/flagged/excluded frames, **Exclude flagged** and **Restore all** actions. Continuing while any flagged frames remain included opens a confirmation, whether or not they have been viewed. Excluded frames do not trigger this reminder. Choosing **Review flagged frames** filters the list and opens the first retained flagged frame. Users can explicitly continue with flagged frames included. Flags are advisory: no frames are excluded automatically. Pixel checks flag images with no finite pixels, constant finite values, or at least 95% of finite pixels sharing the observed maximum; this last check does not claim detector saturation. Unreadable images and dimensions conflicting with the first retained frame are also flagged. Sequence screening uses TransitLab-style lower-quartile sky background and an informational comparison with the group median when the sky differs by more than eight robust deviations, within matching exposure/detector/filter groups of at least five frames. Robust pixel noise remains visible. It does not establish cloud presence or scientific validity. Older ready jobs receive the same cached, read-only checks without re-uploading; warnings do not change the reference revision. **Continue to star selection** opens **Select stars** on the first retained frame. Only this second step exposes target/comparison selection, optional image aids, observation settings and the EXOTIC start action. The user identifies the stars against an AAVSO finder chart and confirms the planet, binning, filter, and observatory settings. Going back preserves exclusions; changing the first retained frame clears the coordinates and image aids, while excluding other frames preserves the star choices. Missing instrument settings require explicit input; MicroObservatory defaults use its EXOTIC filter definition and 2x2 binning unless the FITS header specifies binning.

Only retained frames are staged into `science-input/` under uniform FITS filenames. The worker calibrates private floating-point copies with the same CCDProc routine used for previews, preserving image geometry and Bayer mosaics. Calibration frames are identified by dark/flat/bias folder names or image-type headers. EXOTIC receives no calibration directories, preventing a second calibration. NASA's `cal` folder is treated as darks, following its troubleshooting guide. Original uploads and extracted files remain intact. PNG preview stretching affects display only. `reduction-selection.json` records the user's coordinates, exclusions, settings, and source-to-input filename mapping. The worker writes `inits.json` and invokes:

```bash
python -m exotic.exotic -red /work/<job-id>/inits.json -nea
```

Before queuing and again before staging, supplied calibration files are checked against every retained science frame. The preview and run share checks for image dimensions and known telescope, instrument, binning, gain and flat-filter conflicts. Unreadable or incompatible calibration files are automatically excluded from EXOTIC staging. Review displays their filenames and reasons, and the reduction manifest records the exclusions; the uploaded ZIP and extracted originals remain unchanged. A run can proceed without calibration when no compatible inputs remain. Missing optional headers remain allowed, as do archives without calibration frames. The shared routine selects exposure-compatible darks before choosing the closest available temperature group for each science frame and each flat. Dark exposure scaling requires a master bias; without one, only matching-exposure raw darks are used. Temperature differences over two degrees are recorded as approximate corrections, without inventing a temperature-scaling law. Unknown temperatures and skipped inputs are recorded. Existing calibration flags prevent recalibration. Retained science frames with known detector/filter conflicts cannot be mixed in one reduction. The manifest records each frame's calibration inputs, applied steps and warnings.

CCDProc owns input calibration; EXOTIC owns centroid fitting, photometry, comparison-star optimization, clipping, and transit fitting. The wrapper offers optional, manually started fixed-aperture comparison checks across retained frames: coverage, FWHM, estimated SNR, saturation and relative scatter against other comparisons, never the transiting target. Server-side suggested stars are checked during suggestion generation and their measurements are cached for the selection panel, so applying them does not scan the frames again. Browser-side image suggestions do not include an across-frame check. Measurement/saturation flags are advisory and retain candidates for EXOTIC to evaluate; only confirmed start-frame geometry removes candidates when visible alternatives exist. Recognized MicroObservatory main-camera images use NASA's documented 4095 ADU linearity limit, rather than the FITS 16-bit storage ceiling; an explicit `SATURATE` header takes precedence. SNR remains an approximate ranking diagnostic. It does not smooth the light curve or impose scientific quality thresholds. Existing WCS information can be used by EXOTIC; EXOTIC's own external plate-solving request and automatic AAVSO-star addition remain disabled. Standard filters use EXOTIC's own bandpasses, while custom filters require explicit measured wavelength bounds. This workflow supports monochrome two-dimensional FITS and the four standard header-declared Bayer patterns. Identification uses green previews; CCDProc calibrates staged mosaics before EXOTIC performs its native green demosaicing after explicit filter confirmation. Unexpected interactive prompts terminate with an error rather than waiting indefinitely. A successful process plus a report and plot confirms execution, not scientific validity; users should review the resulting field image, light curve, and diagnostics before submitting.

During registration, EXOTIC measures each star with 20 aperture radii and 19 background annuli per frame. The WebAssembly runtime shares the pixel ordering and nested background histograms across these 380 trials. It reuses a background mode only when the annulus geometry and a conservative rank bound prove that percentile clipping preserves the same value. Unsupported inputs and inconclusive trials keep the per-annulus calculation. The cache lasts one frame. Photutils still evaluates every aperture sum.

The registration count advances after the frame's measurements finish. Progress bars use the current phase's measured counts or the sampler's reported percentage. Steps without a measurement display their current activity. Only the tab controlling a browser observation publishes its progress to the floating window. Other tabs refresh the changed observation by its current IndexedDB key.

Browser previews subscribe to the next worker update on the response they just read. An update during JSON parsing triggers an immediate reread. Leaving the view cancels the subscription. Comparison checks notify readers after saving results and retain a three-second progress check. The browser can warm EXOTIC after four seconds of idle review. Archive imports count transfer and verification time toward the one-second status interval.

The preliminary EXOTIC search keeps the full candidate grid, optimizer and ranking order. Each trial selects its comparison column before masking rows and batches the same 100 draws of 25 residuals for clipping. EXOTIC computes plotting and duration diagnostics when it retains a leader or reference star. Only the preliminary fit can use the optional float64 WebAssembly implementation of PyLightcurve 4.0.4's Claret flux integral. It uses the interpreter's math functions and the original 30-point quadrature table. A failed startup comparison or unsupported input falls back to PyLightcurve. The final posterior fit uses the upstream model.

After editing `services/worker/kernels/claret-flux.c`, regenerate with `python3 scripts/generate-claret.py --build` using LLVM clang and wasm-ld. Build the browser assets with `node scripts/build-browser-runner.mjs` and run `node scripts/test-claret.mjs` to compare fluxes and complete fits byte for byte in the packaged interpreter.

Exposure timestamps are normalized to midpoint UTC on staged copies before EXOTIC reads them. MicroObservatory's precise `UT-OBS` is preferred over rounded `MJD-OBS`. Explicit average-date keys, midpoint/end comments (case insensitive), and `TIMEPIXR` are respected; `DATE-OBS` otherwise follows the FITS start-time convention. Start/end timestamps require a valid exposure duration. Barycentric TDB timestamps remain barycentric. EXOTIC receives midpoint comments, preventing its legacy exposure-offset routine from adding half the exposure again. Original timing headers remain intact in the upload.

The frame endpoint returns full-detail float64 FITS pixels and display metadata as JSON. During frame review, mean-block previews use float32 transport at at most 512 pixels per side, with full-image contrast limits and statistics; paused review stays compact and float64 detail loads only when zooming above 1× or selecting stars. Full-detail downloads yield while playback is active and the preload queue prioritizes the next eight frames. LCO background checks cache compressed display overviews from their already-decoded pixels; existing observations build them on first use. Source file identity, pixel view and display size isolate cached overviews, within the existing preview retention budget. These display buffers never become reduction inputs; contrast, histogram, inversion and zoom change display only. Auto contrast uses full-image median/MAD sky limits and highlight headroom separately for each frame; Full range uses that frame's minimum and maximum. Editing black/white cutoffs or choosing **Manual** holds the same numeric cutoffs across frames, including loading gaps and unreadable images. Contrast mode, intensity scale, inversion and zoom persist for the open observation; reopening it starts with Auto. The optional CCDProc preview creates an average master bias, bias-subtracted exposure-scaled dark current and normalized corrected flat, applying only the compatible calibrations available in the ZIP. It does not smooth/resample stars; reduction uses the same calibration routine on its own copies. Missing or mismatched calibrations are reported; manual selection remains available.

An optional Astrometry.net request privately uploads reference pixels with original FITS headers removed. A background solver exposes real queue/status, cancellation and retries; a successful WCS maps public AAVSO catalog positions as dashed guides. The catalog lookup uses the host of the user's chosen planet, rather than the original FITS target name. Users still choose the stars. Requests and results are bound to the chosen planet, review revision and reference filename, so changing the target or first retained frame cannot reuse the old guides. Late responses for a previous planet are rejected, and the viewer identifies the host used for its catalog guides. Neither calibration nor a successful plate solution is required to start EXOTIC. The server API key belongs only in the private worker environment.

Job state is persisted in SQLite inside the worker volume. Completed results include EXOTIC's residual scatter, transit depth, radius ratio, and comparison star; these are shown directly rather than converted into a synthetic quality score. A failed attempt's output is moved to `previous-attempts/` before a new run, so stale plots or reports cannot make a retry appear successful. EXOTIC's downloaded reference tables are held in a persistent cache volume. If a reference FITS download is corrupt, the worker removes only files Astropy cannot open and retries EXOTIC once. Only the web server can call job endpoints, using an independent internal token. EXOTIC is pinned to version 4.3.1.

Before EXOTIC starts, **Remove upload** stops any ZIP inspection, deletes that upload's private files and job records, and returns to ZIP selection. Once EXOTIC is queued or running, **Cancel reduction** signals its isolated execution and terminates its process group, escalating to a kill after five seconds if needed. Cancelled jobs retain their record and logs but cannot be revived by late progress callbacks or submitted to AAVSO. Completed reductions cannot be cancelled or removed through these controls.

## AAVSO

Application sign-in verifies AAVSO credentials through the private submission service. Only after authentication and observer-code verification does the web server resolve `aavso_accounts` and create an application session. NASA checkout emails do not establish accounts or ownership. The legacy email-code endpoints return HTTP 410. Reconnecting the submission browser must match the signed-in observer code; switching accounts requires signing out.

For account security, the production web service records a signup when it creates an Exoplanet World user and issues a session, and a login when it issues another session. It uses the [Cloudflare visitor address](https://developers.cloudflare.com/fundamentals/reference/http-headers/#cf-connecting-ip) from the request that completes sign-in. The origin must stay restricted to the local tunnel. Missing or malformed addresses are skipped. Failed attempts and submission reconnects do not create entries.

Logins never expire, so the service also records where a signed-in account is used: every request that resolves a session (`currentUser`) records an `active` entry, at most one per account and address each UTC day. The limit is held in memory, so a restart can add one more entry for the day.

Operators can run `node scripts/sign-in-history.mjs OBSERVER_CODE` from the configured checkout to see the last 30 days of UTC timestamps, event types and addresses for that code, newest first. `--all` lists every account with its AAVSO sign-in email and then the addresses more than one account used; `--ip ADDRESS` lists the accounts that used one address. Both read the account list from PostgreSQL on the host. The command uses the existing operator SSH connection and reads records on the host as the web service user. No web endpoint serves the history. Files under the private data root in `account-settings/sign-ins` use AES-256-GCM with separate keys derived per observer from the web session secret. Rotating that secret makes older records unreadable. Lookups exclude expired entries immediately. The web service removes expired files on startup and hourly.

Fresh or legacy databases require the operator-reviewed account mapping schema in
`docs/migrations/aavso-accounts.sql`. Back up the database and resolve duplicate
observer-code ownership before applying it. The migration preserves user IDs and
observations, expires legacy sessions, and does not run at application startup.

Users enter their AAVSO username/email and password in a native Exoplanet World form. A private service signs in using a headless browser. CAPTCHA or MFA pauses automation and opens the existing owner-bound verification screen in that same browser; password fields are masked. Sign-in runs as a bounded background task with JSON progress polling, explicit invalid-credential errors, cancellation, and a five-attempts-per-fifteen-minutes limit. Verified AAVSO cookies are saved in private runtime files with owner-only permissions and survive service restarts. The sign-in form offers “Remember my AAVSO login for submissions”; when enabled, credentials are encrypted with Fernet using a key derived from the private submission-service token, bound to the verified account, and used only to renew expired logins. The opaque session handle is bound to its Exoplanet World user with a signed HttpOnly cookie.

Sign-in starts at the protected v2 account settings portal and completes its Auth0 flow before requesting an API token. An Exosite upload form or session-cookie name never proves authentication: Exosite can expose the form to anonymous visitors. The service waits for the completed portal redirect and settings controls, then verifies the observer code through the authenticated AAVSO API. Exosite uses a separate application session; before attaching results, the service completes its normal login route using the same browser's SSO session. Its temporary API token is not retained or exposed to the frontend. ZIP inspection writes `observing-setup.json` with the telescope, observatory, coordinates, filter, and image dimensions. For recognized NASA instruments, equipment specifications come from NASA's [submission guide](https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/how-to-submit-your-data/). The backend reuses matching site/equipment entries or fills and saves AAVSO's forms. Unrecognized hardware receives an explicit setup error instead of invented specifications. AAVSO CAPTCHA or additional verification pauses the workflow in the existing verification screen; the service does not bypass it. A stalled redirect is reported as a loading failure, without asserting a verification requirement or directing users to an unrelated browser session.

Sign-in verifies the account without creating or preparing observing setups. When the user submits a completed reduction, the same authenticated browser checks the observer code, prepares the observing setup once using the final observation settings, attaches the real EXOTIC report and images, accepts the user-approved disclosure, and submits. Exoplanet World records AAVSO's result and receipt. No AAVSO password, API token, or AAVSO cookie is saved in Postgres, logs, or traces. Private session and credential files live under the submitter’s runtime cache, outside release archives. A browser session expires after four hours idle or twelve hours total; saved credentials can renew it without prompting. Renewing a login re-verifies the expected observer code before submission. Sign-out closes the browser and deletes the account’s saved cookies and credentials. CAPTCHA, MFA and invalid passwords still require user interaction.

Sign-in and reconnection count successful status reads toward the 1.2-second interval. During submission, the dashboard sends the last active progress revision on repeat reads. The private service can wait up to 850 ms for a change to that job. New stages, verification prompts and receipts wake waiting readers. This reads local progress only and makes no additional AAVSO requests.

### Measuring AAVSO delays

Run `python3 scripts/aavso-timing-report.py --live --days 7` from the operator checkout.
The command reads only timing events from the submission service journal.
It groups each flow by outcome and counts stages taking over five seconds.
Each stage includes all of its visits within one operation. Nested waits are
charged only to the innermost stage. The 90th percentile is shown for at
least ten samples. These are server times and exclude web polling and initial
file transfer. An empty window means no measurements were found.

The service records durations, flow and outcome without identifiers, URLs,
page content or credentials. `api_queue` measures contention, `api_spacing`
measures the delay between API calls described in the
[AAVSO API overview](https://docs.aavso.org/overview-1), and `person` covers
the owner's interactive steps. `upload_response` includes the final form
submission and navigation. `receipt_wait` counts time between searches and
`receipt_check` covers finding and matching the original report.

Each AAVSO report search page has a three-second navigation timeout and one
five-second retry after a half-second pause. The pause releases the shared
portal slot. Rate limiting, an explicit backoff request or a maintenance page
stops the search immediately. Human verification and archive transfers have
separate timeouts. Before upload, a search outage leaves the report unsent
and stops any remaining batch. After upload, an outage leaves the receipt
unconfirmed and blocks resubmission. A successful search that has yet to
list a new record still follows the delayed receipt checks.

When an upload loses its connection to the submission service, the next
check looks up the original attempt before starting a new search. A late
receipt confirms the upload. A definitive rejection before upload makes
the report retryable. **Resubmit** checks for an exact report and sends it
only when the completed search finds no match. If AAVSO acknowledged the
upload but the receipt is pending, the only action is **Check receipt**.
Background checks never upload.

## Trust boundaries

- ZIP/FITS inputs are untrusted and are unpacked only by the isolated worker with path, entry-count, and byte limits.
- Sessions are opaque, hashed in Postgres, `HttpOnly`, `SameSite=Lax`, and `Secure` on HTTPS origins.
- Artifact routes check both job ownership and a worker-produced file allowlist.
- The worker port must remain private in production.
- The submission service has no public port and receives only allowlisted artifacts from the owning completed job.
- A receipt or acknowledgement blocks resubmission. A retry reserves the reviewed attempt and report together and checks for duplicates before sending. The submission service runs one AAVSO attempt at a time without a per-account attempt limit.
- Every public contribution must be reconciled to a real AAVSO record before gallery publication.
- Production submission should preserve the exact EXOTIC version, initialization file, logs, checksum, and AAVSO receipt.

Existing EXOTIC normalized-flux reports can also be imported and refitted through native `-pre -ov` mode. Original BJD_TDB measurements and orbital metadata are preserved; stellar parameters and original observing setup require explicit review. A circular-orbit geometry visualizer is clearly separated from the scientific fit. See [scientific review tools](scientific-review.md) for workflows, limits and version compatibility.
