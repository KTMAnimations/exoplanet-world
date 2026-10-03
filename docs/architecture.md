# Architecture

TransitBridge separates user-facing orchestration from scientific computation and authenticated third-party submission.

```mermaid
flowchart LR
    U[Student or mentor] --> W[Next.js workspace]
    W --> O[(Object storage)]
    W --> D[(Postgres)]
    W --> Q[Job queue]
    Q --> X[Isolated EXOTIC worker]
    X --> O
    W --> A[AAVSO token API]
    W --> C[Local browser connector]
    C --> E[AAVSO Exosite form]
```

## Web application

The current Next.js application contains a public organization homepage, an empty-by-default observation workspace, progressive intake, and a functional AAVSO token verification route. It does not seed user identities, observations, fit results, submission receipts, or sample results into the product interface.

One contribution record should power two projections:

- **My observations:** authenticated access to ownership, raw files, reduction history, review state, AAVSO status, receipts, and every contribution matched to the account's verified observer code.
- **Light curve gallery:** public access to approved plots, target and telescope metadata, observation date, a stable contribution ID, and primary/secondary AAVSO observer codes. Names, email addresses, and private account details are excluded.

Submissions made before TransitBridge may be imported after their AAVSO record identifier and observer code are verified. These records are labeled **Imported from AAVSO** rather than presented as platform-produced reductions. The inaugural imported record is AAVSO contribution `18518` for HATS-43 b, attributed publicly to primary observer code `RVBA` and secondary observer code `MOBS`.

Production persistence should add:

- Postgres for accounts, cohorts, jobs, reviews, and contribution records.
- S3-compatible object storage with short-lived upload/download URLs.
- A durable queue such as Redis + Dramatiq or a cloud-native job queue.
- Authentication through an application identity provider.

## EXOTIC worker

The worker runs separately from the web process. Each real job gets a dedicated work directory, generated `inits.json`, resource limits at the container/orchestrator layer, and a fixed EXOTIC version. Its HTTP implementation is intentionally small; replace the in-memory executor with a durable queue before serving multiple organizations.

Real execution invokes:

```bash
exotic -red /work/<job-id>/inits.json
```

The job runner does not accept arbitrary command arguments and constrains dataset/work paths to configured roots.

## AAVSO integration

The web API accepts an AAVSO token only long enough to call the documented account and equipment endpoints. The prototype does not persist tokens.

Exosite submission is performed locally by the browser connector:

1. TransitBridge prepares and validates the report and image bundle.
2. The user explicitly confirms the submission.
3. The connector opens the AAVSO form in the user's browser session.
4. It maps saved site/equipment IDs, attaches the files, accepts the required disclosure, and submits the native form.
5. It returns the success or validation response to TransitBridge.

The connector never reads or exports the user's AAVSO cookies. Raw passwords and cookies must never be sent to TransitBridge.

## Trust boundaries

- Treat FITS/ZIP uploads as untrusted; scan, size-limit, and unpack them in an isolated service.
- Encrypt retained AAVSO API tokens with a managed KMS, or keep them only in the local connector.
- Use single-use signed URLs for submission files instead of base64 messages in production.
- Require a user confirmation immediately before every external submission.
- Preserve the exact EXOTIC version, configuration, logs, checksums, and reviewer decision for reproducibility.
- Rate-limit all calls to AAVSO and NASA services.
