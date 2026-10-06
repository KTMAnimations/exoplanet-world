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

One contribution has two projections:

- **My observations:** the signed-in AAVSO account’s uploads, progress, real artifacts, and submission state. The Submitted tab filters that account’s jobs; it does not use the public Gallery.
- **Gallery:** verified public records with target metadata and AAVSO observer codes. Names, emails, tokens, and account details are excluded.

The existing HATS-43 b record is labeled **Imported from AAVSO** because contribution `18518` predates Exoplanet World. Its attachments are read from AAVSO's archive; a missing original fitted graph is linked to AAVSO, not recreated. Website submissions require a real receipt, and attribution comes from the submitted report rather than the user's current profile. Public report downloads retain scientific data and observer codes but omit contact/name/free-text headers. Original private files remain unchanged. Records are not hidden merely for lacking the older checkout's protocol manifest.

## Worker

Each job has a dedicated directory. Upload inspection validates ZIP paths and expansion limits, reads FITS metadata, and lists the science frames in observation-time order. It does not select stars. The interface first opens the separate **Exclude frames** tab with the first frame selected and its image visible beside the frame list (above it on mobile). Clicking anywhere on a frame card opens its preview, except the separate inclusion checkbox: checked means included, and unchecking excludes it. Selected cards have a green left bar; flagged cards keep their red background and warning text. The list has filters for all/flagged/excluded frames, **Exclude flagged** and **Restore all** actions. Continuing while any flagged frames remain included opens a confirmation, whether or not they have been viewed. Excluded frames do not trigger this reminder. Choosing **Review flagged frames** filters the list and opens the first retained flagged frame. Users can explicitly continue with flagged frames included. Flags are advisory: no frames are excluded automatically. Pixel checks flag images with no finite pixels, constant finite values, or at least 95% of finite pixels sharing the observed maximum; this last check does not claim detector saturation. Unreadable images and dimensions conflicting with the first retained frame are also flagged. Sequence screening adds median sky background, robust pixel noise and advisory outlier flags within matching exposure/detector/filter groups of at least five frames. It does not establish cloud presence or scientific validity. Older ready jobs receive the same cached, read-only checks without re-uploading; warnings do not change the reference revision. **Continue to star selection** opens **Select stars** on the first retained frame. Only this second step exposes target/comparison selection, optional image aids, observation settings and the EXOTIC start action. The user identifies the stars against an AAVSO finder chart and confirms the planet, binning, filter, and observatory settings. Going back preserves exclusions; changing the first retained frame clears the coordinates and image aids, while excluding other frames preserves the star choices. Missing instrument settings require explicit input; MicroObservatory defaults use its EXOTIC filter definition and 2x2 binning unless the FITS header specifies binning.

Only retained frames are copied into `science-input/`. The copies preserve FITS bytes, including headers, pixel values, and compression. Uniform filenames allow EXOTIC to read nested archives and mixed FITS extensions without dropping files. Calibration frames are identified by dark/flat/bias folder names or image-type headers and copied into separate calibration folders. NASA's `cal` folder is treated as darks, following its troubleshooting guide. Original uploads and extracted files remain intact. PNG preview stretching affects display only. `reduction-selection.json` records the user's coordinates, exclusions, settings, and source-to-input filename mapping. The worker writes `inits.json` and invokes:

```bash
python -m exotic.exotic -red /work/<job-id>/inits.json -nea
```

Before queuing and again before staging, supplied calibration files are checked against every retained science frame. The preview and run share checks for image dimensions and known telescope, instrument, binning, gain and flat-filter conflicts. Unreadable or incompatible calibration files are automatically excluded from EXOTIC staging. Review displays their filenames and reasons, and the reduction manifest records the exclusions; the uploaded ZIP and extracted originals remain unchanged. A run can proceed without calibration when no compatible inputs remain. Missing optional headers remain allowed, as do archives without calibration frames. Compatible inputs retain their original bytes. Preview-only temperature selection and CCDProc processing are not applied to EXOTIC inputs.

EXOTIC owns calibration, centroid fitting, photometry, comparison-star optimization, clipping, and transit fitting. The wrapper offers separate advisory fixed-aperture comparison diagnostics across retained frames: coverage, FWHM, estimated SNR, saturation and relative scatter against other comparisons, never the transiting target. It does not smooth the light curve or impose scientific quality thresholds. Existing WCS information can be used by EXOTIC; EXOTIC's own external plate-solving request and automatic AAVSO-star addition remain disabled. Standard filters use EXOTIC's own bandpasses, while custom filters require explicit measured wavelength bounds. This workflow supports monochrome two-dimensional FITS and the four standard header-declared Bayer patterns. Identification uses green previews; EXOTIC calibrates original mosaics and performs its native green demosaicing after explicit filter confirmation. Unexpected interactive prompts terminate with an error rather than waiting indefinitely. A successful process plus a report and plot confirms execution, not scientific validity; users should review the resulting field image, light curve, and diagnostics before submitting.

The viewer receives original float64 FITS pixels through `?format=pixels`; contrast, histogram, inversion and zoom change display only. Auto contrast uses Astropy ZScale separately for each frame; Full range uses that frame's minimum and maximum. Editing black/white cutoffs or choosing **Manual** holds the same numeric cutoffs across frames, including loading gaps and unreadable images. Contrast mode, intensity scale, inversion and zoom persist for the open observation; reopening it starts with Auto. The PNG endpoint remains compatible. The optional CCDProc preview creates an average master bias, bias-subtracted exposure-scaled dark current and normalized corrected flat, applying only the compatible calibrations available in the ZIP. It does not smooth/resample stars or replace EXOTIC input. Missing or mismatched calibrations are reported; manual selection remains available.

An optional Astrometry.net request privately uploads reference pixels with original FITS headers removed. A background solver exposes real queue/status, cancellation and retries; a successful WCS maps public AAVSO catalog positions as dashed guides. The catalog lookup uses the host of the user's chosen planet, rather than the original FITS target name. Users still choose the stars. Requests and results are bound to the chosen planet, review revision and reference filename, so changing the target or first retained frame cannot reuse the old guides. Late responses for a previous planet are rejected, and the viewer identifies the host used for its catalog guides. Neither calibration nor a successful plate solution is required to start EXOTIC. The server API key belongs only in the private worker environment.

Job state is persisted in SQLite inside the worker volume. Completed results include EXOTIC's residual scatter, transit depth, radius ratio, and comparison star; these are shown directly rather than converted into a synthetic quality score. A failed attempt's output is moved to `previous-attempts/` before a new run, so stale plots or reports cannot make a retry appear successful. EXOTIC's downloaded reference tables are held in a persistent cache volume. If a reference FITS download is corrupt, the worker removes only files Astropy cannot open and retries EXOTIC once. Only the web server can call job endpoints, using an independent internal token. EXOTIC is pinned to version 4.3.1.

Before EXOTIC starts, **Remove upload** stops any ZIP inspection, deletes that upload's private files and job records, and returns to ZIP selection. Once EXOTIC is queued or running, **Cancel reduction** signals its isolated execution and terminates its process group, escalating to a kill after five seconds if needed. Cancelled jobs retain their record and logs but cannot be revived by late progress callbacks or submitted to AAVSO. Completed reductions cannot be cancelled or removed through these controls.

## AAVSO

Application sign-in verifies AAVSO credentials through the private submission service. Only after authentication and observer-code verification does the web server resolve `aavso_accounts` and create an application session. NASA checkout emails do not establish accounts or ownership. The legacy email-code endpoints return HTTP 410. Reconnecting the submission browser must match the signed-in observer code; switching accounts requires signing out.

Existing data requires the operator-reviewed migration in `docs/migrations/aavso-accounts.sql` before deploying this authentication change. See `docs/aavso-account-migration.md`. No startup schema code performs this migration.

Users enter their AAVSO username/email and password in a native Exoplanet World form. A private service signs in using a headless browser; no screenshots, remote mouse/keyboard input, or desktop stream is exposed. Sign-in runs as a bounded background task with JSON progress polling, explicit invalid-credential errors, cancellation, and a five-attempts-per-fifteen-minutes limit. Verified AAVSO cookies are saved in private runtime files with owner-only permissions and survive service restarts. The sign-in form offers “Remember my AAVSO login for submissions”; when enabled, credentials are encrypted with Fernet using a key derived from the private submission-service token, bound to the verified account, and used only to renew expired logins. The opaque session handle is bound to its Exoplanet World user with a signed HttpOnly cookie.

After Exosite login, the service follows the normal SSO flow into the v2 account settings portal before requesting its API token. Exosite and the v2 portal use separate session cookies, so the first login alone cannot authorize the account API. The service waits for the completed redirect, then reads the observer code through the authenticated AAVSO API. Its temporary API token is not retained or exposed to the frontend. ZIP inspection writes `observing-setup.json` with the telescope, observatory, coordinates, filter, and image dimensions. For recognized NASA instruments, equipment specifications come from NASA's [submission guide](https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/how-to-submit-your-data/). The backend reuses matching site/equipment entries or fills and saves AAVSO's forms. Unrecognized hardware receives an explicit setup error instead of invented specifications. AAVSO CAPTCHA or additional verification is surfaced as an interaction-required error; the service does not bypass it.

When the user submits a completed reduction, the same authenticated browser checks the observer code, prepares the observing setup, attaches the real EXOTIC report and images, accepts the user-approved disclosure, and submits. Exoplanet World records AAVSO's result and receipt. No AAVSO password, API token, or AAVSO cookie is saved in Postgres, logs, or traces. Private session and credential files live under the submitter’s runtime cache, outside release archives. A browser session expires after four hours idle or twelve hours total; saved credentials can renew it without prompting. Renewing a login re-verifies the expected observer code before submission. Sign-out closes the browser and deletes the account’s saved cookies and credentials. CAPTCHA, MFA and invalid passwords still require user interaction.

## Trust boundaries

- ZIP/FITS inputs are untrusted and are unpacked only by the isolated worker with path, entry-count, and byte limits.
- Sessions are opaque, hashed in Postgres, `HttpOnly`, `SameSite=Lax`, and `Secure` on HTTPS origins.
- Artifact routes check both job ownership and a worker-produced file allowlist.
- The worker port must remain private in production.
- The submission service has no public port and receives only allowlisted artifacts from the owning completed job.
- A job is reserved before submission, rate-limited, and cannot be submitted twice after a receipt or an uncertain result.
- Every public contribution must be reconciled to a real AAVSO record before gallery publication.
- Production submission should preserve the exact EXOTIC version, initialization file, logs, checksum, and AAVSO receipt.

Existing EXOTIC normalized-flux reports can also be imported and refitted through native `-pre -ov` mode. Original BJD_TDB measurements and orbital metadata are preserved; stellar parameters and original observing setup require explicit review. A circular-orbit geometry visualizer is clearly separated from the scientific fit. See [scientific review tools](scientific-review.md) for workflows, limits and version compatibility.
