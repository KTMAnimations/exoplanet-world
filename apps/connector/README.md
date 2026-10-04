# ExoRelay AAVSO Connector

The connector sends a reviewed ExoRelay package through the user's existing AAVSO browser session. AAVSO passwords and cookies stay in the browser.

## Load locally

1. Open `chrome://extensions`.
2. Turn on **Developer mode**.
3. Choose **Load unpacked** and select this directory.
4. Sign in to AAVSO normally.

The development manifest trusts only `http://localhost:3000` and the AAVSO submission origin. Add the deployed HTTPS origin to both `host_permissions` and the app content script before packaging a production build.

## Message contract

The web app posts `EXORELAY_SUBMIT` with a job ID, AAVSO site/equipment IDs, the EXOTIC report, and its supporting images. Files are base64-encoded because the connector and website are both running locally; a hosted release should use single-use signed artifact URLs.
