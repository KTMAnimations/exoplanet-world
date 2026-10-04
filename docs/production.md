# Production checklist

The Compose stack is a complete single-host deployment. It is appropriate for a controlled pilot once these settings are applied.

## Required configuration

- Serve the web container behind HTTPS and set `NEXT_PUBLIC_APP_URL` to that exact origin.
- Generate separate high-entropy session, worker, and database secrets.
- Disable local login codes and configure a verified Resend sender.
- Keep Postgres and the worker off the public network; expose only the web service.
- Set reverse-proxy upload and request timeouts above the configured ZIP size and EXOTIC run time.
- Rate-limit the sign-in-code and upload endpoints at the reverse proxy.
- Back up the Postgres volume and both runtime storage directories.
- Add retention rules for raw FITS archives and document them for participants.

## Browser connector

- Add the HTTPS origin to `host_permissions` and the matching content-script entry.
- Build icons and publish the extension through the Chrome Web Store.
- Re-test field mapping whenever AAVSO changes the Exosite form.

## Operations

- Monitor `/api/health` and worker disk consumption.
- Keep worker concurrency at one until CPU and memory behavior is measured on the deployment host.
- Review every first-time target result before submission; a completed numerical fit is not by itself a scientific quality pass.
- Keep the radius-ratio uncertainty gate enabled; noisy Exoplanet Watch data can move the point estimate while remaining statistically consistent with the published prior.
- Preserve checksums, `inits.json`, EXOTIC logs, outputs, and the AAVSO receipt for reproducibility.
