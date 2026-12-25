# Architecture

```mermaid
flowchart LR
    U[Participant] --> W[Next.js web]
    W --> D[(Postgres)]
    W --> O[(Private storage)]
    W --> X[EXOTIC worker]
    X --> O
    W --> S[Submission service]
    S --> E[AAVSO Auth0 and Exosite]
```

## Web

The Next.js server owns sessions, upload streaming, job ownership, worker sync, artifact delivery and AAVSO profile checks. Postgres holds users, observer-code mappings, sessions, job status, metadata and artifact manifests. ZIPs and results stay in private storage. Nothing in the UI is synthesized: every value comes from EXOTIC output.

Routes: `/` (public), `/observations`, `/observations/new`, `/observations/new/archive`, `/observations/[id]`, `/gallery`, `/settings`. The URL selects the open observation. Frame exclusions and review drafts are kept in browser storage per observation and revision.

The archive screen imports public data from MicroObservatory ([docs](microobservatory-import.md)) and LCO BANZAI ([docs](lco-import.md)). Original FITS are kept intact.

Search indexing prefers `https://exoplanet.world`. `www` redirects. Only `/observations` and `/gallery` are in the sitemap; settings, new reductions and private observations are `noindex`.

My observations is the signed-in account's own jobs. The gallery lists verified public records with target metadata and AAVSO observer codes only, never names, emails or tokens. Imported records (HATS-43 b, AAVSO contribution 18518) are labelled "Imported from AAVSO" and read from AAVSO's archive. Public report downloads drop contact, name and free-text headers.

## Worker

Each job has its own directory. Inspection validates ZIP paths and expansion limits, reads FITS metadata and lists science frames in time order. It does not pick stars.

Review is two steps. Exclude frames flags (never auto-excludes) frames with no finite pixels, constant pixels, at least 95% of finite pixels at the maximum, unreadable data, or dimensions that differ from the first retained frame. Sky background is screened by lower quartile within groups of at least five frames with matching exposure, detector and filter; a difference over eight robust deviations is informational. Select stars then takes target and comparison stars, image aids and observation settings, and starts EXOTIC. Missing instrument settings need explicit input.

Only retained frames are staged into `science-input/` with uniform names. The worker calibrates float copies with CCDProc (bias, scaled dark, flat), chooses exposure-compatible darks first and the closest temperature group second, and records differences over 2 degrees. Dark scaling needs a master bias. Incompatible calibration files are excluded and listed. EXOTIC gets no calibration folders. `reduction-selection.json` records coordinates, exclusions, settings and filename mapping. Then:

```bash
python -m exotic.exotic -red /work/<job-id>/inits.json -nea
```

CCDProc calibrates; EXOTIC does centroiding, photometry, comparison optimization and the transit fit. Optional comparison checks report coverage, FWHM, SNR, saturation and scatter against other comparisons. They are advisory. MicroObservatory main-camera saturation uses 4095 ADU unless the header sets `SATURATE`. EXOTIC's own plate solving and AAVSO star addition are disabled. Monochrome 2D FITS and the four header-declared Bayer patterns are supported. Prompts that would wait for input fail the run. A finished run proves execution, not scientific validity.

Timestamps are normalized to midpoint UTC on staged copies. `UT-OBS` is preferred over `MJD-OBS`; average-date keys, midpoint or end comments and `TIMEPIXR` are respected; `DATE-OBS` is a start time. Start or end times need a valid exposure. TDB stays TDB. Originals are untouched.

Frame previews send mean-block float32 at most 512 px per side; full float64 loads on zoom or star selection. Display settings never feed reductions. Astrometry.net requests upload pixels without FITS headers, and results are bound to the chosen planet, review revision and reference filename. The API key lives only in the worker environment. See [plate solving](plate-solving.md).

Job state is SQLite in the worker volume. A failed attempt's output moves to `previous-attempts/` before a retry. EXOTIC's reference tables use a persistent cache; if a reference FITS is corrupt, the worker removes unreadable files and retries once. Only the web server calls job endpoints, with an internal token. **Remove upload** works before EXOTIC starts. **Cancel reduction** signals the process group and kills after 5 seconds. Cancelled jobs keep their record and cannot be submitted.

The browser runner has a WebAssembly Claret flux integral for the preliminary fit. After editing `services/worker/kernels/claret-flux.c`, run `python3 scripts/generate-claret.py --build` (needs LLVM clang and wasm-ld), `node scripts/build-browser-runner.mjs` and `node scripts/test-claret.mjs`. See [browser execution](browser-execution.md).

Existing EXOTIC reports can be imported and refitted with `-pre -ov`; see [scientific review](scientific-review.md).

## AAVSO

Sign-in verifies credentials through the submission service. Only after the observer code is confirmed does the web server resolve `aavso_accounts` and create a session. Legacy email-code endpoints return 410. The account schema is `docs/migrations/aavso-accounts.sql`; apply it by hand after backing up and resolving duplicate observer codes. It expires legacy sessions and never runs at startup.

The submission service logs in with a headless browser through the account settings portal and Auth0, then verifies the observer code through the AAVSO API. An Exosite form or cookie name alone proves nothing. Sign-in is a background task with progress polling, cancellation and a limit of five attempts per 15 minutes. CAPTCHA or MFA pauses automation and opens the verification screen; it is never bypassed.

Session cookies are saved in private runtime files (owner-only) and survive restarts. A session ends after 4 idle hours or 12 total. "Remember my AAVSO login" stores credentials Fernet-encrypted with a key derived from `EXOPLANET_WORLD_SUBMISSION_TOKEN`, bound to the account, and only used to renew. No password, token or cookie goes to Postgres, logs or traces. Sign-out deletes them.

Submitting runs in the same browser: check the observer code, prepare site and equipment once from the final settings, upload the EXOTIC report and images, accept the disclosure, record the receipt. `observing-setup.json` comes from ZIP inspection. Equipment for recognized NASA instruments follows NASA's [submission guide](https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/how-to-submit-your-data/); unrecognized hardware fails with a setup error.

Setup and upload rules:

- Saved sites match within 0.0001 degrees and 1 m elevation. Equipment must match name and verified site ID. Edited records are never rewritten.
- Equipment comments are limited to 509 characters (`COMMENTS_LIMIT` in `services/submission/app/setup.py`); longer ones use a compact form. Filters outside the accepted list in `aavso_filters.py` (worker and submission copies) go in as EXOTIC's custom filter with their exact passband.
- The report's observer code must match the connected account.
- Pre-upload steps retry up to 3 times. Nothing retries after the final Submit click; a failure there is `uncertain` and blocks retry until reconciled in AAVSO.
- One attempt runs at a time with no per-account limit; others queue within a 20-minute budget. An exact-report check runs before every upload. API calls keep AAVSO's 10-second spacing.
- Success needs positive success text ("Upload Successful") or a new receipt. A linked record must match the report bytes. Accepted but unlisted uploads stay unconfirmed and block another upload. **Check receipt** never uploads; **Resubmit** sends only if the search finds no match.

Login history for security: the web service logs a signup, login or daily `active` entry per account and Cloudflare address (`CF-Connecting-IP`; the origin must stay behind the tunnel). Files under `account-settings/sign-ins` in the data root are AES-256-GCM encrypted with per-observer keys derived from the session secret, kept 30 days. Read them with `node scripts/sign-in-history.mjs OBSERVER_CODE` (`--all`, `--ip ADDRESS`) on the host. Rotating the session secret makes old records unreadable.

AAVSO delay report: `python3 scripts/aavso-timing-report.py --live --days 7`. It reads timing events from the submission journal (durations, flow and outcome only).

## Trust boundaries

- ZIP and FITS input is untrusted. Only the worker unpacks it, with path, entry-count and byte limits.
- Sessions are opaque, hashed in Postgres, `HttpOnly`, `SameSite=Lax`, `Secure` on HTTPS.
- Artifact routes check job ownership and a worker file allowlist.
- Worker and submission ports stay private. The submission service receives only allowlisted artifacts from the owner's completed job.
- A receipt or acknowledgement blocks resubmission.
- Every gallery entry must match a real AAVSO record.
