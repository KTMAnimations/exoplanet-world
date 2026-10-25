# AAVSO submission audit — 2026-10-07

The [archived October 8 follow-up](https://github.com/KTMAnimations/exoplanet-world/blob/82a973bbc6f1ff090607f8d18e16055141e46c7a/docs/submission-audit-2026-10-08.md) inspected the signed-in
portal and confirmed the false site-mismatch cause. It supersedes this report's
assumptions about numeric settings options and required equipment site/geometry
controls.

## Scope and evidence

Reviewed the dashboard confirmation/progress flow, owned-job API and attempt
claims, submission transport, browser authentication/renewal and saved sessions,
site/equipment creation and verification, artifact validation, upload and receipt
classification. Automated tests cover the supported connected-session flow.
Validation passed: 64 submission-service tests, 96 JavaScript tests, TypeScript
checking, ESLint (one existing unrelated warning), and the production build.

The screenshot's exact account state was not available: computer control denied
access to Chrome. No account entries were changed and no live observation was
submitted during this audit. These changes fix reproducible code defects; they
do not establish which defect caused that particular live attempt.

## Findings and fixes

| Finding | Resulting behavior |
| --- | --- |
| Selecting a saved site immediately read fields while its asynchronous loading could still be pending. | Observe main-frame AAVSO document/XHR/fetch requests before changing the selector; wait for completion, the selected ID and stable visible field values. Failed requests and bounded timeouts stop setup. |
| Save verification used a fixed delay, counted hidden errors, and selected the first matching Save control. | Wait for save requests and stable form values; require exactly one visible Save button and inspect visible validation errors. Reopen settings and verify persisted records. |
| Unrecognized site fields could trigger repeated site creation. | Stop with a field-identification error before creating another site. |
| Missing metadata could become the literal string `None` in the remote site form. | Reject missing, nonfinite or out-of-range latitude, longitude or elevation before browser setup. |
| Site matching tolerated roughly two kilometres in coordinates and 50 metres in elevation. | Require the reviewed coordinates within 0.0001 degrees and elevation within one metre. |
| An equipment entry for another MicroObservatory telescope could be rewritten; missing site association was accepted. | Match the telescope-specific equipment name and verified site ID, check required hardware/detector/filter fields, and reuse matching records without rewriting them. |
| Optional detector geometry/filter fields could silently be omitted despite being needed for exoplanet submission. | Require those fields. Use the same unambiguous option matcher during filling and saved-record verification. |
| A verified ID absent from a still-loading dependent dropdown could fall back to another record. | Wait for that exact ID; fail instead of selecting another site/equipment. |
| Files were checked after remote setup changes, and report/account observer codes were not compared. | Check bounded, contained artifacts and the report's single observer-code header before setup changes. Reject a code that differs from the connected account. |
| Direct credential submissions could bypass verified-account/setup checks. | The submission endpoint requires a verified connected browser session with its owner and observer code. Sign-in remains handled by the connection service. |
| Any success-alert element or existing receipt link could count as acceptance. | Require positive visible success text or a new receipt. Explicit validation errors mean rejection; conflicting receipt/error evidence means uncertain. |
| An unexpected redirect after clicking Submit could be reported as a retryable rejection. | Treat post-click navigation failures as uncertain and block retries until reviewed. |
| Preparation timeout/browser failure was indistinguishable from a lost upload receipt. | Before the upload stage, return a retryable setup error. After that stage, preserve uncertain status. |
| Session persistence after acceptance could lose an otherwise confirmed result. | Return the upload result without a post-upload session persistence operation. Authentication renewal still persists cookies before upload. |
| An attempt-record insertion failure left an unreleased job claim. | Release that attempt's claim as failed when dispatch never started. |
| A delayed response/expiry recovery could overwrite a newer submission state. | Bind final/error updates to the attempt ID; expiry recovery compares the previous submission JSON. |
| Service-busy/validation responses could block retries as uncertain, and unrecognized statuses could be treated as failed. | Known pre-dispatch 429/422 responses remain retryable. Invalid/unknown service results raise a transport error and preserve uncertainty. |
| A submission or check that started while another was running failed after one second. | Queue it behind the running one, cancellable, within the same 20-minute attempt budget. A queue that never clears ends as a retryable failure before any upload. |
| A page-load failure before upload ended the attempt. | Retry the pre-upload steps up to three times. Never retry after the final Submit click. |
| A new record linked by AAVSO's receipt page was ignored, and one search miss made an upload uncertain. | Download the linked record and require the exact report bytes, then search again over two minutes before reporting an unconfirmed upload. |
| An unclear post-submit page gave no detail, and a re-rendered form's field errors were not recognised. | Report the page address and visible notices. Field errors on the re-rendered upload form, without success text or a new receipt, are a rejection. |
| A duplicate-check search that did not finish before upload, or a check of an attempt that never uploaded, made the observation uncertain. | Nothing was sent, so both remain retryable failures. A check of an uncertain attempt still never clears its uncertainty. |
| Attempt failures recorded only the final message. | Log each unsuccessful attempt's outcome and last step, without credentials or page content. |
| A five-attempts-per-15-minutes account limit also counted automatic AAVSO checks, so dashboard reloads blocked real submissions. | Remove the limit. One attempt runs at a time, and the exact-report check precedes every upload. |
| Exosite's success notice, "Upload Successful" on a fresh upload form, was not recognised, so accepted uploads depended on a lagging search and were often left unconfirmed. | Recognise that notice. An accepted upload whose record search has not listed it yet stays unconfirmed, says AAVSO accepted it, and blocks another upload until the record is found. |
| Exosite now returns a server error, saving nothing, for EXOTIC labels that reuse an AAVSO code with an instrument-specific description (Astrodon ExoPlanet-BB as CBB, PanSTARRS z-short as ZS). | Autofilled filters outside the accepted list (`aavso_filters.py`, shared by the worker and submitter) reduce with EXOTIC's custom form and their exact passband. Existing reports are uploaded and packaged with only that label rewritten; EXOTIC's output and the original filter name in the notes are kept. |
| Exosite returns a server error, saving nothing, when the selected equipment's comments exceed what it stores with a submission (509 characters accepted, 577 and 600 not). Long LCO filter names produced shortened equipment names whose comments repeated the full name. | Equipment comments that would exceed 509 characters use a compact description with the full identity once and the same measurements. Accepted descriptions are unchanged, so existing equipment still matches. Every inventoried LCO camera and filter is tested. |
| Equipment saved by earlier releases keeps its over-long description in each observer's AAVSO account; adding a compliant record beside it would leave an unused duplicate. | When the only difference is the app's own earlier description, unchanged by the observer, the next submission shortens that description; AAVSO saves the edit as a replacement record and retires the old one, so the account keeps the same number of records. Observer-edited records are never rewritten. Confirmed October 25, 2026: Qatar-1 b (TFN 0m4a, record 19076) and K2-33 b (OGG 2m0a, record 19077), which had crashed on every earlier upload, were accepted. |

## Existing controls checked

Ownership and same-origin checks precede upload; explicit consent is required.
Completed reductions with report/images are required. Job claims prevent concurrent
requests for the same observation. The service serializes uploads and checks AAVSO
for the exact report before each one; there is no per-account attempt limit. Submitted and uncertain states cannot be automatically retried.
Browser owner/observer checks and encrypted owner-bound saved sessions are covered
by tests. Artifact paths resolve within the job directory, including symlinks;
per-file/combined sizes are bounded. Navigation/resource hosts are restricted.
API requests retain the required ten-second spacing. Credentials, cookies and
tokens are not returned to the browser or written into this report.

## Scientific metadata and remaining verification

Site values come from the persisted, reviewed observation settings, including the
values actually used for reduction. Hardware templates remain restricted to the
recognized MicroObservatory/Table Mountain instruments. Their published equipment
specifications were checked against [NASA's submission instructions](https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/how-to-submit-your-data/).
[AAVSO's contribution guidance](https://aavso.org/contributing-data/) requires the
observing location and equipment to be registered.

The saved-site matcher allows 0.0001 degrees of coordinate rounding and one metre
of elevation difference. Unknown instruments require review rather than a generic template.

Live verification still needs an authorized signed-in account: open Sites, select
each record, verify populated coordinates/elevation and absence of duplicate
creation on repeated preparation; verify telescope/site/filter equipment linkage;
then submit an approved observation once and check the resulting AAVSO record.
External outages, session expiry and AAVSO interface changes remain possible;
setup failures stop before upload, and unclear post-upload outcomes require review.
