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

## AAVSO

The AAVSO API token is used for one verification request and is not retained. Only the observer code and non-secret profile metadata are saved.

Final submission runs in a short-lived server browser:

1. Exoplanet World loads the reviewed report and images for the authenticated owner.
2. The user presses **Submit with AAVSO**.
3. The private service creates an isolated browser context and signs in through AAVSO's Auth0 flow with the credentials supplied for that attempt.
4. It verifies the return to `apps.aavso.org`, matches the saved site and equipment, attaches the real files, accepts the required disclosure, and submits the form.
5. Exoplanet World records AAVSO's result and receipt before the browser context is destroyed.

The password and AAVSO cookies exist only in memory for the duration of the request. They are not stored in Postgres, browser storage, logs, screenshots, traces, or a persistent browser profile. CAPTCHA and additional verification are not bypassed; those attempts stop with an interaction-required result.

## Trust boundaries

- ZIP/FITS inputs are untrusted and are unpacked only by the isolated worker with path, entry-count, and byte limits.
- Sessions are opaque, hashed in Postgres, `HttpOnly`, `SameSite=Lax`, and `Secure` on HTTPS origins.
- Artifact routes check both job ownership and a worker-produced file allowlist.
- The worker port must remain private in production.
- The submission service has no public port and receives only allowlisted artifacts from the owning completed job.
- A job is reserved before submission, rate-limited, and cannot be submitted twice after a receipt or an uncertain result.
- Every public contribution must be reconciled to a real AAVSO record before gallery publication.
- Production submission should preserve the exact EXOTIC version, initialization file, logs, checksum, and AAVSO receipt.
