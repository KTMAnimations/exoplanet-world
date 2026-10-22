# Exoplanet World

Optional local computation, including frame review and star selection:
[Local workspace setup and operator activation](docs/local-execution.md).

We are working to increase accessibility of astronomy and exoplanet research for interested high-school students without access to equipment and resources. Exoplanet World allows students to meaningfully contribute to scientific literature by providing data analysis methods to produce publishable light curve graphs, submitting that data for real astronomers to use, and giving students the opportunity to attain coauthorship status on professional astronomy/astrophysics papers.

The public landing page is at `/`, and public contact information is at `/contact`.
Research calls to action lead to `/observations`: sign in, import telescope data or upload a NASA Exoplanet Watch checkout ZIP, run EXOTIC, review the light curve, and prepare an AAVSO submission.

Production domain: [exoplanet.world](https://exoplanet.world)

Exoplanet World connects students with NASA Exoplanet Watch data and prepares
their research contributions for AAVSO. The homepage includes NASA/JPL/Caltech
and AAVSO logos alongside Caltech and UC Santa Barbara wordmarks in a banner.

## HCB application follow-up

As of **20 October 2026**, HCB fiscal sponsorship is **pending**, not approved.
**Ask Jane in a few days (around 23 October 2026) whether Exoplanet World was accepted.**
After acceptance, ask for the public project/donation URL and update the support link
using [HCB's fiscal sponsorship wording](https://hcb.hackclub.com/branding).
The application status and HCB information link are omitted from the public page.

## What works

- Verified AAVSO accounts and private observation history.
- Safe ZIP inspection and FITS metadata extraction.
- Direct MicroObservatory imports and public LCO BANZAI sequence search/import.
- User-selected target and comparison stars, sequence-background screening, comparison diagnostics, and confirmed observation settings before EXOTIC runs.
- Real-pixel FITS contrast/zoom controls, optional CCDProc calibration previews, and private Astrometry.net/ASTAP plate-solving guides and AAVSO/Gaia comparison-star suggestions.
- A persistent Python worker running the pinned `exotic==4.3.1` pipeline.
- Real EXOTIC plots, reports, field images, logs, submission packages, and parsed quality metrics.
- Supported Bayer green-channel processing, existing EXOTIC report refitting, and an illustrative transit geometry visualizer.
- A public gallery containing verified records only; people are identified by AAVSO observer code, never by private profile details.
- Dated CITISENS processing and transit-prediction inclusion on gallery cards, submitted observations, and their results.
- One-click AAVSO submission through an isolated, short-lived browser session.

## Run it

Production runs native systemd services and PostgreSQL 17 on Oracle. See
[deployment and migration](docs/automatic-deployment.md) for native manual releases.
Do not use Docker. For local development, install Node 22+, Python 3.11 and PostgreSQL 17,
create the `exoplanet_world` database/user matching `.env`, and install the Python requirements
in separate worker/submission virtual environments.

Existing configuration and sessions remain compatible with the
[project name migration](docs/project-name-migration.md).

```bash
cp .env.example .env
npm ci
npm run dev
```

The web service binds to loopback only. Put Cloudflare Tunnel or another trusted reverse proxy in front of it for an internet-facing deployment.

For local development, set `NEXT_PUBLIC_APP_URL=http://localhost:3000` and open that address; production uses `https://exoplanet.world`. Sign in with a verified AAVSO account, then upload the ZIP supplied by the Exoplanet Watch checkout email; processing may take several minutes.

In separate terminals with the corresponding Python environments activated, set
`EXOPLANET_WORLD_WORKER_TOKEN` / `EXOPLANET_WORLD_SUBMISSION_TOKEN` to the matching `.env` values and
run `npm run worker` / `npm run submission`. Install Chromium with
`python -m playwright install --with-deps --only-shell chromium` in the submission environment.

Runtime inputs and results are stored under `runtime/`; PostgreSQL uses its native data directory.

Stop local processes with Ctrl-C. Production is managed with the `exoplanet-world-*` systemd services.

## AAVSO submission

1. Upload the NASA ZIP and let inspection identify the observation and telescope.
2. Review the images, optionally exclude visibly unusable frames, and match the target and comparison stars to an AAVSO finder chart on any retained frame. Confirm the planet name, binning, filter, and observatory values against the dataset README and header. Sign in to AAVSO, then explicitly start EXOTIC.
3. After reviewing a completed reduction, press **Submit with AAVSO** and accept AAVSO's data-sharing terms.

Users sign into AAVSO through a native form. The private submitter authenticates in a headless browser, reads the observer code, prepares site/equipment from the uploaded ZIP, uploads the real EXOTIC report and images when the user submits, and records the receipt. Verified session cookies are saved in private runtime storage and restored after service restarts. With “Remember my AAVSO login for submissions” enabled, account-bound credentials are encrypted using a key derived from the private submission-service token and used for automatic reauthentication. Credentials never enter the database or logs. Sessions last up to four idle hours or twelve total hours; sign-out removes the saved login and cookies. CAPTCHA/additional verification pauses automation and opens the account's existing verification screen.

## Production configuration

CITISENS tracking reads the [official published JSON](https://epw.ipac.caltech.edu/results/datasets/exoplanet_watch_results.json).
A shared index in `EXOPLANET_WORLD_DATA_ROOT/.citisens/snapshot.json` persists across releases.
Viewing the tracker triggers at most one conditional source check per day; failures retry after an hour and retain the last good set.
Only exact AAVSO record IDs establish matches. Missing records mean unknown coverage, and ephemeris inclusion does not establish publication or coauthor credit.
The UI shows the dataset's publication date; a successful check does not change that date. No database migration or additional scheduled service is needed.

Before exposing the app to the internet:

- Set strong independent values for `EXOPLANET_WORLD_SESSION_SECRET`, `EXOPLANET_WORLD_WORKER_TOKEN`, `EXOPLANET_WORLD_SUBMISSION_TOKEN`, and `EXOPLANET_WORLD_POSTGRES_PASSWORD`.
- Set `NEXT_PUBLIC_APP_URL` to the HTTPS origin.
- Keep the worker private, set upload/body limits at the reverse proxy, and back up Postgres plus `runtime/`.
- Keep both internal services private; expose only the HTTPS web origin.

See [architecture](docs/architecture.md) for the trust boundaries and [production notes](docs/production.md) for a deployment checklist.

Production code comes from committed GitHub `main` through the
[native release command](docs/automatic-deployment.md). GitHub workflows run only
when manually requested; GitHub CI is not required for native releases. Agents
should follow the [runnable release instructions](docs/automatic-deployment.md#agent-quick-start),
which use the ignored operator configuration already on this laptop.
See [checkout reconciliation](docs/checkout-reconciliation.md)
for the integrated changes, version decisions and remaining verification.

## Development

```bash
npm install
npm run dev
npm run check
python3 -m pip install -r services/worker/requirements-test.txt
python3 -m compileall -q services/worker/app
PYTHONPATH=services/worker python3 -m unittest discover -s services/worker/tests
python3 -m compileall -q services/submission/app
PYTHONPATH=services/submission python3 -m unittest discover -s services/submission/tests
```

Worker tests require the scientific dependencies and the API test client:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r services/worker/requirements-test.txt
PYTHONPATH=services/worker .venv/bin/python -m unittest discover -s services/worker/tests
```

## Repository

```text
exoplanet-world/
├── src/                 Next.js interface, auth, job, artifact, and AAVSO routes
├── services/worker/     FastAPI worker, FITS inspection, and EXOTIC execution
├── services/submission/ Private, ephemeral AAVSO browser submission service
├── public/              Verified public contribution artifacts
├── docs/                Architecture and deployment notes
└── runtime/             Local uploads and results (ignored by Git)
```

Exoplanet World orchestrates [EXOTIC](https://github.com/rzellem/EXOTIC), the reduction software used by [NASA Exoplanet Watch](https://science.nasa.gov/citizen-science/exoplanet-watch/), and prepares data for [AAVSO Exosite](https://apps.aavso.org/exosite/submit). Preserve the licenses and attribution requirements of every upstream project and artifact.

Exoplanet World's original code is available under the [MIT License](LICENSE). Third-party software, artifacts, and services retain their own terms.

Plate-solver setup, compatibility and suggestion checks: [docs/plate-solving.md](docs/plate-solving.md).

Additional review tools, color-camera requirements, report refitting and version limitations: [docs/scientific-review.md](docs/scientific-review.md).
