# TransitBridge

An independent student research network and guided workspace for turning raw Exoplanet Watch telescope frames into reviewed, attributable AAVSO submission packages.

![TransitBridge product overview](docs/screenshots/workspace.png)

TransitBridge is designed to remove the handoffs between observation checkout, local files, EXOTIC configuration, output review, AAVSO formatting, and authenticated submission.

> [!IMPORTANT]
> TransitBridge is an independent prototype. It is not an official NASA, JPL, Caltech, Exoplanet Watch, or AAVSO product, and those organizations do not endorse it.

## Product principles

- The workspace starts empty. It never seeds a target, fit, observer, receipt, or contribution.
- Scientific results are displayed only from real EXOTIC artifacts.
- Private observation history stays empty until account-linked data exists; the gallery includes only verified public records.
- Public surfaces attribute contributions by AAVSO observer code without listing participant names or exposing private observer profiles.
- AAVSO passwords and session cookies stay in the user's browser.

## What is implemented

- Responsive organization homepage, private observation history, public contribution archive, progressive intake, and private setup.
- Email-gated handoff to the official Exoplanet Watch checkout and a dedicated NASA ZIP drop screen.
- AAVSO token verification against the observer-code and equipment endpoints.
- Container-ready Python worker that pins `exotic==4.3.1` and invokes `exotic -red inits.json` only for supplied datasets.
- Manifest V3 connector for handing a reviewed package to the native Exosite form through the user's existing AAVSO session.
- Docker, Compose, CI, accessible navigation, mobile layouts, and reduced-motion support.

The account control is currently a page-local prototype, not verified authentication. The product does not yet upload datasets to the worker from the web interface or persist jobs. Selecting a file in the current workbench records only the real local filename and size; it does not simulate a reduction.

## Why a browser connector?

AAVSO's token-authenticated API exposes account and equipment data, while Exosite submission is handled by an authenticated multipart web form. The connector keeps that final interaction local:

- AAVSO cookies are never exported.
- TransitBridge never receives the user's AAVSO password.
- The user confirms each external submission.
- AAVSO receives the package in the user's own authenticated session.

See [the architecture notes](docs/architecture.md) for trust boundaries and the production design.

## Quick start

Requirements: Node.js 22+ and npm.

```bash
npm install
npm run dev
```

Open [http://localhost:3000](http://localhost:3000).

Run production checks with:

```bash
npm run check
```

## Run with Docker

```bash
docker compose up --build
```

The web application is available at `http://localhost:3000`; the worker is bound to `127.0.0.1:8001`.

Real reductions expect an unpacked dataset below `./data` and write artifacts below `./work`. Production should replace local bind mounts with object storage and the in-memory executor with a durable queue.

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
├── src/                       Next.js interface and API routes
│   ├── app/api/aavso/profile AAVSO token verification
│   ├── components/           Observation index, detail, and workspace
│   └── lib/                  Browser connector client contract
├── services/worker/          FastAPI + EXOTIC reduction worker
├── apps/connector/           Local-session AAVSO browser connector
├── public/contributions/     Verified public contribution plots
├── public/reference/         Attributed real reference artifact
├── docs/                     Architecture and product screenshot
└── .github/workflows/        Build and syntax checks
```

## Production work remaining

- Application authentication and private student/mentor roles.
- Postgres models for organizations, jobs, reviews, and contribution records.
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

The repository retains an attributed EXOTIC sample artifact for development provenance, but it is not presented as a user observation or result in the product interface.

## License

TransitBridge's original code is available under the [MIT License](LICENSE). Third-party software, artifacts, and services retain their own terms and licenses.
