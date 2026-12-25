# Exoplanet World

Web app that helps high-school students reduce exoplanet transit observations with EXOTIC, review the light curve and submit it to AAVSO for NASA Exoplanet Watch. Live at [exoplanet.world](https://exoplanet.world).

Three services: a Next.js web app, a FastAPI worker that runs EXOTIC (pinned `exotic==4.3.1`), and a FastAPI submission service that drives a headless browser against AAVSO.

## Run locally

Needs Node 22+, Python 3.11 and PostgreSQL 17. Create the `exoplanet_world` database and user from `.env`.

```bash
cp .env.example .env
npm ci
npm run dev
```

Set `NEXT_PUBLIC_APP_URL=http://localhost:3000`. In two more terminals, each with its own Python environment, export the matching `EXOPLANET_WORLD_WORKER_TOKEN` / `EXOPLANET_WORLD_SUBMISSION_TOKEN` from `.env` and run:

```bash
npm run worker
npm run submission
```

The submission environment also needs Chromium: `python -m playwright install --with-deps --only-shell chromium`.

Uploads and results go under `runtime/` (ignored by Git). Optional browser and local execution: [docs/local-execution.md](docs/local-execution.md).

Production runs native systemd services and PostgreSQL. All three services bind to loopback; put a reverse proxy in front. Secrets and checklist: [docs/production.md](docs/production.md). Release steps: [release quick start](docs/automatic-deployment.md#release-quick-start).

Settings still read the old `EXORELAY_*` names when the `EXOPLANET_WORLD_*` name is unset, and old session cookies keep working.

## Tests

```bash
npm run check
python3 -m venv .venv
.venv/bin/python -m pip install -r services/worker/requirements-test.txt
PYTHONPATH=services/worker .venv/bin/python -m unittest discover -s services/worker/tests
PYTHONPATH=services/submission .venv/bin/python -m unittest discover -s services/submission/tests
```

`npm run check` runs lint, the Node tests and a production build.

## Docs

- [Architecture](docs/architecture.md): components, trust boundaries, AAVSO sign-in and submission
- [Production](docs/production.md): deployment checklist
- [Automatic deployment](docs/automatic-deployment.md): native release process
- [Storage retention](docs/storage-retention.md): what expires and when
- [Site activity](docs/site-activity.md): usage report
- [Local execution](docs/local-execution.md), [browser execution](docs/browser-execution.md)
- [Plate solving](docs/plate-solving.md), [scientific review](docs/scientific-review.md)
- Imports: [LCO](docs/lco-import.md), [MicroObservatory](docs/microobservatory-import.md), [raw archives](docs/raw-archive-import.md)
- [Planet selection](docs/planet-selection.md), [recommendations](docs/planet-recommendations.md), [name compatibility](docs/planet-name-compatibility.md), [candidate reductions](docs/candidate-reductions.md)

## Fiscal sponsor

Exoplanet World is fiscally sponsored by The Hack Foundation (Hack Club) through HCB, a 501(c)(3) nonprofit. Donations go through [HCB](https://hcb.hackclub.com/donations/start/exoplanet-world) via `/donate`; the URL lives in `src/lib/nonprofit.ts`. The sponsor's EIN is not an EIN for this project. Follow [HCB's brand guidelines](https://hcb.hackclub.com/branding) for wording.

## Licence

Original code is under the [MIT License](LICENSE). Third-party software, data and services keep their own terms; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). The logos in `public/affiliations` belong to their owners and are not covered by the MIT License.

Built on [EXOTIC](https://github.com/rzellem/EXOTIC) and [AAVSO Exosite](https://apps.aavso.org/exosite/submit).
