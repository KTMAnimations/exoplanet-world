# TransitBridge

One guided workspace for turning raw Exoplanet Watch telescope frames into reviewed, attributable AAVSO submissions.

![TransitBridge scientific review workspace](docs/screenshots/workspace.png)

TransitBridge removes the file wrangling, configuration hunting, and repeated profile entry from the citizen-science pipeline. Students can request a dataset, upload its ZIP, run EXOTIC, understand the resulting light curve, assemble an AAVSO package, and submit through their own authenticated browser session.

> [!IMPORTANT]
> This is an independent prototype. It is not an official NASA, JPL, Caltech, Exoplanet Watch, or AAVSO product and those organizations do not endorse it.

## What is implemented

- Responsive end-to-end product interface covering dataset intake, reduction, scientific review, and submission.
- Interactive demo analysis with realistic transit metrics, quality checks, warnings, and contribution history.
- AAVSO token verification against the documented observer-code and equipment endpoints.
- Container-ready Python worker that pins `exotic==4.3.1` and invokes `exotic -red inits.json` for real jobs.
- Safe worker demo mode for development without installing or running the scientific pipeline.
- Manifest V3 connector that fills and submits the native Exosite form using the user's existing AAVSO session.
- Cohort and mentor views for school astronomy groups.
- Docker, Compose, CI, accessibility, mobile layouts, and reduced-motion support.

The browser demo intentionally simulates the final success receipt. It does not submit demonstration data to AAVSO. The connector and worker contracts are present for wiring to authenticated users, persisted jobs, and generated artifacts.

## Why a browser connector?

AAVSO offers a token-authenticated API for observer codes and equipment, but its current public schema does not expose an Exosite upload endpoint. The visible submission form is an authenticated multipart form with site, equipment, report, images, consent, and CSRF fields.

The connector performs that final form submission locally:

- AAVSO cookies stay in the browser and are never exported.
- TransitBridge never sees the user's AAVSO password.
- The user confirms each submission in TransitBridge.
- AAVSO receives the submission under the user's own account, observer code, site, and equipment.

See [the architecture notes](docs/architecture.md) for the trust boundaries and production design.

## Quick start

Requirements: Node.js 22+ and npm.

```bash
npm install
npm run dev
```

Open [http://localhost:3000](http://localhost:3000). The initial workspace opens on the scientific-review step so the full interface is immediately visible.

Useful demo paths:

- Select **New analysis** to inspect the upload experience.
- Select **EXOTIC reduction**, then **Run EXOTIC** to see job progress.
- Select **Prepare submission** to inspect the validated package.
- Use `demo-aavso-token` in the AAVSO connection modal to test verification without credentials.
- Browse **Contributions**, **Exeter cohort**, and **Settings** in the sidebar.

Run production checks with:

```bash
npm run check
```

## Run with Docker

```bash
docker compose up --build
```

The web application is available at `http://localhost:3000`; the worker is bound to `127.0.0.1:8001`.

Real reductions expect an unpacked dataset below `./data` and write artifacts below `./work`. The production system should replace local bind mounts with object storage and the worker's in-memory executor with a durable queue.

## Browser connector

To load the development connector:

1. Open `chrome://extensions`.
2. Enable **Developer mode**.
3. Choose **Load unpacked**.
4. Select [`apps/connector`](apps/connector).
5. Sign in to AAVSO normally when prompted.

The development manifest trusts only `http://localhost:3000` and `https://apps.aavso.org`. Add the production TransitBridge origin before packaging the extension.

## Repository layout

```text
transitbridge/
├── src/                       Next.js workspace and API routes
│   ├── app/api/aavso/profile AAVSO token verification
│   ├── components/           Product workflow and light curve
│   └── lib/                  Browser connector client contract
├── services/worker/          FastAPI + EXOTIC reduction worker
├── apps/connector/           Local-session AAVSO browser connector
├── docs/                     Architecture and product screenshots
└── .github/workflows/        Build and syntax checks
```

## Production work remaining

- Application authentication and verified student/mentor roles.
- Postgres models for organizations, cohorts, reviews, and contribution records.
- Direct-to-object-storage multipart uploads for large FITS archives.
- ZIP/FITS inspection in a quarantined ingestion worker.
- Redis or cloud queue orchestration with streamed progress.
- Generation and strict validation of the final AAVSO report and FOV image.
- Short-lived signed artifact URLs for the connector.
- Receipt parsing and archive-status reconciliation.
- Extension signing, review, and a production origin allowlist.
- End-to-end testing against an AAVSO staging or explicitly authorized test account.

## External projects

TransitBridge orchestrates [EXOTIC](https://github.com/rzellem/EXOTIC), the reduction software used by [NASA Exoplanet Watch](https://science.nasa.gov/citizen-science/exoplanet-watch/), and prepares data for [AAVSO Exosite](https://apps.aavso.org/exosite/submit). Preserve EXOTIC's license and citation requirements when distributing production images.

## License

TransitBridge's original code is available under the [MIT License](LICENSE). Third-party software and services retain their own terms and licenses.
