# Exoplanet World

We built this so anyone, high school students included, can do real exoplanet research without owning a telescope. You pick a night of telescope data, run NASA's EXOTIC software on it, check the light curve, and send it to the AAVSO, where NASA's Exoplanet Watch picks it up. A good light curve can get your name on a paper.

It's live at [exoplanet.world](https://exoplanet.world).

![The exoplanet.world homepage](docs/images/home.jpg)

## What you can do with it

Grab a night of public data from Las Cumbres Observatory, MicroObservatory, the Liverpool Telescope, NOIRLab or ESO's SPECULOOS telescopes, or upload frames from your own telescope. The site works out where your star sits in each frame, suggests comparison stars, and EXOTIC measures how much the star dims while the planet passes in front of it.

![WASP-39 b passing in front of its star on 7 June 2024](public/contributions/exotic-wasp-39b-2024-06-07-submitted.png)

That's WASP-39 b on 7 June 2024: 558 frames from a 2 m LCO telescope in Hawaii. The planet blocks about 2.5% of its star's light.

The reduction runs in your browser, so there's nothing to install and your computer does the work. Turn on auto mode before bed and it works through dozens of nights on its own. In the morning you look over the light curves, toss the bad ones and submit the rest in one go.

Every verified result shows up in the public gallery, along with a leaderboard of observers.

![The light curve gallery](docs/images/gallery.png)

## Search Roman observations

[Roman searches](https://exoplanet.world/roman) can find transit and microlensing signals in public WFI catalogs, calibrated images and uploaded light curves. Start with the commissioning field or an offline simulation. Each search keeps a private record of the measurements, model fits, cross-checks and reviewer notes. Download the evidence for independent review. Roman results stay out of the public gallery and AAVSO queue.

The [Roman guide](docs/roman.md) covers the web interface, [command line](docs/roman-cli.md), [multi-field campaigns](docs/roman-campaign.md), verification and reporting.

Teachers can run it as a class or club project. [Get in touch](https://exoplanet.world/contact#educators) and we'll help you set it up.

## How it works, roughly

Three parts. A Next.js site, a Python worker that runs EXOTIC 4.3.1 when a reduction happens on our server instead of in your browser, and a small Python service that submits results to AAVSO for you. PostgreSQL keeps the accounts and observations. In the browser, EXOTIC runs on WebAssembly in a web worker.

## Running it

You need Node 22+, Python 3.11 and PostgreSQL 17. Create the `exoplanet_world` database and user from `.env`, then:

```bash
cp .env.example .env
npm ci
npm run dev
```

Set `NEXT_PUBLIC_APP_URL=http://localhost:3000`. Then open two more terminals, each with its own Python environment, export the matching `EXOPLANET_WORLD_WORKER_TOKEN` and `EXOPLANET_WORLD_SUBMISSION_TOKEN` from `.env`, and start the worker and the submission service:

```bash
npm run worker
npm run submission
```

The submission service also needs Chromium: `python -m playwright install --with-deps --only-shell chromium`.

Uploads and results go in `runtime/`, which git ignores. For running it on a real server, see [production](docs/production.md) and the [release quick start](docs/automatic-deployment.md#release-quick-start).

Tests:

```bash
npm run check  #lint, tests and build
python3 -m venv .venv
.venv/bin/python -m pip install -r services/worker/requirements-test.txt
PYTHONPATH=services/worker .venv/bin/python -m unittest discover -s services/worker/tests
PYTHONPATH=services/submission .venv/bin/python -m unittest discover -s services/submission/tests
```

## More docs

- [Architecture](docs/architecture.md), [storage](docs/storage-retention.md), [site activity](docs/site-activity.md)
- [Browser execution](docs/browser-execution.md), [local execution](docs/local-execution.md), [plate solving](docs/plate-solving.md)
- Imports: [LCO](docs/lco-import.md), [MicroObservatory](docs/microobservatory-import.md), [ESO and NOIRLab](docs/raw-archive-import.md)
- [Scientific review](docs/scientific-review.md), [planet selection](docs/planet-selection.md), [recommendations](docs/planet-recommendations.md), [planet names](docs/planet-name-compatibility.md), [candidates](docs/candidate-reductions.md)

## Licence

Our code is under the [MIT License](LICENSE). EXOTIC and the other software, data and services we use keep their own terms, listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). The logos in `public/affiliations` belong to their owners.

Built on [EXOTIC](https://github.com/rzellem/EXOTIC) and [AAVSO Exosite](https://apps.aavso.org/exosite/submit).
