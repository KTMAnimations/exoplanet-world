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

The Next.js server owns passwordless sessions, upload streaming, job ownership, worker synchronization, private artifact delivery, and AAVSO profile verification. Postgres stores users, one-time codes, sessions, job status, metadata, and artifact manifests. ZIPs and generated files remain in shared private storage; no scientific result is synthesized in the interface.

One contribution has two projections:

- **My observations:** the signed-in user's uploads, progress, real artifacts, and submission state.
- **Gallery:** verified public records with target metadata and AAVSO observer codes. Names, emails, tokens, and account details are excluded.

The existing HATS-43 b record is labeled **Imported from AAVSO** because contribution `18518` predates Exoplanet World.

## Worker

Each job has a dedicated directory. Upload inspection validates ZIP paths and expansion limits, confirms that at least one science FITS image is readable, and reads its metadata. When a reduction starts, the worker supplies best-effort target and comparison coordinate seeds solely to keep EXOTIC non-interactive, writes `inits.json`, and invokes:

```bash
python -m exotic.exotic -red /work/<job-id>/inits.json -nea
```

Job state is persisted in SQLite inside the worker volume. Completed results include EXOTIC's residual scatter, transit depth, radius ratio, and comparison star; these are shown directly rather than converted into a synthetic quality score. EXOTIC's downloaded reference tables are held in a persistent cache volume. If a reference FITS download is corrupt, the worker removes only files Astropy cannot open and retries EXOTIC once. Only the web server can call job endpoints, using an independent internal token. EXOTIC is pinned to version 4.3.1.

Before EXOTIC starts, **Remove upload** stops any ZIP inspection, deletes that upload's private files and job records, and returns to ZIP selection. Once EXOTIC is queued or running, **Cancel reduction** signals its isolated execution and terminates its process group, escalating to a kill after five seconds if needed. Cancelled jobs retain their record and logs but cannot be revived by late progress callbacks or submitted to AAVSO. Completed reductions cannot be cancelled or removed through these controls.

## AAVSO

Users enter their AAVSO username/email and password in a native Exoplanet World form. A private service signs in using a headless browser; no screenshots, remote mouse/keyboard input, or desktop stream is exposed. Sign-in runs as a bounded background task with JSON progress polling, explicit invalid-credential errors, cancellation, and a five-attempts-per-fifteen-minutes limit. Credentials are used only for sign-in and are not attached to the resulting session. AAVSO cookies remain in memory. The opaque session handle is bound to its Exoplanet World user with a signed HttpOnly cookie.

After login, the service reads the observer code through the authenticated AAVSO API. Its temporary API token is not retained or exposed to the frontend. ZIP inspection writes `observing-setup.json` with the telescope, observatory, coordinates, filter, and image dimensions. For recognized NASA instruments, equipment specifications come from NASA's [submission guide](https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/how-to-submit-your-data/). The backend reuses matching site/equipment entries or fills and saves AAVSO's forms. Unrecognized hardware receives an explicit setup error instead of invented specifications. AAVSO CAPTCHA or additional verification is surfaced as an interaction-required error; the service does not bypass it.

When the user submits a completed reduction, the same authenticated browser checks the observer code, prepares the observing setup, attaches the real EXOTIC report and images, accepts the user-approved disclosure, and submits. Exoplanet World records AAVSO's result and receipt. No AAVSO password, API token, or AAVSO cookie is saved in Postgres, logs, traces, or a persistent browser profile. A session expires after four hours idle or twelve hours total; sign-out explicitly closes it. Restarting the submission service requires signing in again.

## Trust boundaries

- ZIP/FITS inputs are untrusted and are unpacked only by the isolated worker with path, entry-count, and byte limits.
- Sessions are opaque, hashed in Postgres, `HttpOnly`, `SameSite=Lax`, and `Secure` on HTTPS origins.
- Artifact routes check both job ownership and a worker-produced file allowlist.
- The worker port must remain private in production.
- The submission service has no public port and receives only allowlisted artifacts from the owning completed job.
- A job is reserved before submission, rate-limited, and cannot be submitted twice after a receipt or an uncertain result.
- Every public contribution must be reconciled to a real AAVSO record before gallery publication.
- Production submission should preserve the exact EXOTIC version, initialization file, logs, checksum, and AAVSO receipt.
