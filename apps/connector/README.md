# TransitBridge AAVSO Connector

The connector keeps AAVSO credentials and session cookies inside the user's browser. TransitBridge sends it a reviewed package only after the user confirms submission.

## Load locally

1. Open `chrome://extensions`.
2. Turn on **Developer mode**.
3. Choose **Load unpacked** and select this directory.
4. Open AAVSO once and sign in normally.

The development manifest trusts only `http://localhost:3000` and the AAVSO submission origin. Add the production TransitBridge origin before publishing the extension.

## Submission message

The web app posts `TRANSITBRIDGE_SUBMIT` with a job ID, AAVSO site/equipment IDs, one report file, and one or more images. Files are base64-encoded in the prototype. Production packages should use short-lived signed download URLs to avoid large extension messages.
