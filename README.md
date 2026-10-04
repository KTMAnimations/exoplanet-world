# ExoRelay

ExoRelay is the working platform for the Exoplanet Commons: sign in, upload a NASA Exoplanet Watch checkout ZIP, run EXOTIC, review the real light curve, and prepare an AAVSO submission from one workspace.

> [!IMPORTANT]
> ExoRelay is an independent project. It is not an official NASA, JPL, Caltech, Exoplanet Watch, or AAVSO product, and those organizations do not endorse it.

## What works

- Passwordless email-code accounts and private observation history.
- Safe ZIP inspection and FITS metadata extraction.
- Automatic target and comparison-star selection from the first science frame.
- A persistent Python worker running the pinned `exotic==4.3.1` pipeline.
- Real EXOTIC plots, reports, field images, logs, submission packages, and parsed quality metrics.
- A public gallery containing verified records only; people are identified by AAVSO observer code, never by private profile details.
- A local Chrome connector that submits through the user's own AAVSO session without sending AAVSO cookies or passwords to ExoRelay.

## Run it

Requirements: Docker Desktop or another Docker Engine with Compose.

```bash
cp .env.example .env
docker compose up --build
```

Before inviting a test user, configure `RESEND_API_KEY` and an `EXORELAY_EMAIL_FROM` address on a verified sending domain in `.env`. Resend's `onboarding@resend.dev` sender can only deliver to the Resend account owner and is not sufficient for a pilot. Open [http://localhost:3000](http://localhost:3000), then upload the ZIP supplied by the Exoplanet Watch checkout email; processing may take several minutes.

For developer-only work without an email provider, set `EXORELAY_DEV_LOGIN=true` and read the one-time code from `docker compose logs web`. Development codes are never returned to the browser.

The first build also downloads EXOTIC's scientific Python stack and is slower than later starts.

Runtime inputs and results are stored under `runtime/`. Postgres data uses the `exorelay-postgres` Docker volume.

Stop the app with:

```bash
docker compose down
```

## AAVSO connector

1. Open `chrome://extensions`.
2. Turn on **Developer mode**.
3. Choose **Load unpacked** and select [`apps/connector`](apps/connector).
4. Sign in to AAVSO in the same browser.
5. In ExoRelay setup, follow the links to find your observer code, add a site and equipment, then paste the token shown on AAVSO's authenticated API token page.

The connector matches the observation to the saved AAVSO site and equipment, then fills and submits the native Exosite form only after the user presses **Submit with AAVSO**. The local manifest allows only `http://localhost:3000` and `https://apps.aavso.org`.

## Production configuration

Before exposing the app to the internet:

- Set strong independent values for `EXORELAY_SESSION_SECRET`, `EXORELAY_WORKER_TOKEN`, and `EXORELAY_POSTGRES_PASSWORD`.
- Set `NEXT_PUBLIC_APP_URL` to the HTTPS origin.
- Set `EXORELAY_DEV_LOGIN=false`, then configure `RESEND_API_KEY` and a verified `EXORELAY_EMAIL_FROM` address.
- Keep the worker private, set upload/body limits at the reverse proxy, and back up Postgres plus `runtime/`.
- Add the production origin to the connector manifest and distribute the extension through the Chrome Web Store.

See [architecture](docs/architecture.md) for the trust boundaries and [production notes](docs/production.md) for a deployment checklist.

## Development

```bash
npm install
npm run dev
npm run check
python3 -m compileall -q services/worker/app
node --check apps/connector/service-worker.js
node --check apps/connector/content-app.js
node --check apps/connector/content-aavso.js
```

## Repository

```text
exorelay/
├── src/                 Next.js interface, auth, job, artifact, and AAVSO routes
├── services/worker/     FastAPI worker, FITS inspection, and EXOTIC execution
├── apps/connector/      Local-session AAVSO browser connector
├── public/              Verified public contribution artifacts
├── docs/                Architecture and deployment notes
└── runtime/             Local uploads and results (ignored by Git)
```

ExoRelay orchestrates [EXOTIC](https://github.com/rzellem/EXOTIC), the reduction software used by [NASA Exoplanet Watch](https://science.nasa.gov/citizen-science/exoplanet-watch/), and prepares data for [AAVSO Exosite](https://apps.aavso.org/exosite/submit). Preserve the licenses and attribution requirements of every upstream project and artifact.

ExoRelay's original code is available under the [MIT License](LICENSE). Third-party software, artifacts, and services retain their own terms.
