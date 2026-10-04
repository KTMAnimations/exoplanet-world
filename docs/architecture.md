# Architecture

ExoRelay separates account and job orchestration from scientific computation and authenticated third-party submission.

```mermaid
flowchart LR
    U[Participant] --> W[Next.js workspace]
    W --> D[(Postgres)]
    W --> O[(Private upload and artifact storage)]
    W --> X[EXOTIC worker]
    X --> O
    W --> A[AAVSO token API]
    W --> C[Local browser connector]
    C --> E[AAVSO Exosite]
```

## Web and persistence

The Next.js server owns passwordless sessions, upload streaming, job ownership, worker synchronization, private artifact delivery, and AAVSO profile verification. Postgres stores users, one-time codes, sessions, job status, metadata, and artifact manifests. ZIPs and generated files remain in shared private storage; no scientific result is synthesized in the interface.

One contribution has two projections:

- **My observations:** the signed-in user's uploads, progress, real artifacts, and submission state.
- **Gallery:** verified public records with target metadata and AAVSO observer codes. Names, emails, tokens, and account details are excluded.

The existing HATS-43 b record is labeled **Imported from AAVSO** because contribution `18518` predates ExoRelay.

## Worker

Each job has a dedicated directory. The worker validates ZIP paths and expansion limits, requires at least 20 science FITS frames, reads the FITS headers, identifies the target and comparison candidates from the first frame, writes `inits.json`, and invokes:

```bash
python -m exotic.exotic -red /work/<job-id>/inits.json -nea
```

Job state is persisted in SQLite inside the worker volume. Completed results include EXOTIC's residual scatter, transit depth, radius ratio, and comparison star; these are shown directly rather than converted into a synthetic quality score. Only the web server can call job endpoints, using an independent internal token. EXOTIC is pinned to version 4.3.1.

## AAVSO

The AAVSO API token is used for one verification request and is not retained. Only the observer code and non-secret profile metadata are saved.

Final submission stays in the browser:

1. ExoRelay loads the reviewed report and images for the authenticated owner.
2. The user presses **Submit with AAVSO**.
3. The connector opens the native Exosite form in the user's AAVSO session.
4. It matches the telescope metadata to the user's saved site and equipment, attaches the real files, accepts the required disclosure, and submits the form.

The connector never reads or exports AAVSO cookies. ExoRelay never receives the user's AAVSO password.

## Trust boundaries

- ZIP/FITS inputs are untrusted and are unpacked only by the isolated worker with path, entry-count, and byte limits.
- Sessions are opaque, hashed in Postgres, `HttpOnly`, `SameSite=Lax`, and `Secure` on HTTPS origins.
- Artifact routes check both job ownership and a worker-produced file allowlist.
- The worker port must remain private in production.
- Every public contribution must be reconciled to a real AAVSO record before gallery publication.
- Production submission should preserve the exact EXOTIC version, initialization file, logs, checksum, and AAVSO receipt.
