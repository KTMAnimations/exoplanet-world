"""Run against a production Next.js build, e.g. python scripts/test-aavso-reconnect.py http://127.0.0.1:3000.

The first reconnect once failed only in bundled JS. Load the real page and
static assets, but intercept every API request, including the upload.
"""
import base64
import sys
from urllib.parse import urlsplit
from uuid import uuid4

from playwright.sync_api import sync_playwright


def check(origin):
    job_id = str(uuid4())
    path = f"/observations/{job_id}"
    timestamp = "2026-11-02T12:00:00.000Z"
    user = dict(id=str(uuid4()), observerCode="TEST", displayName="Test")
    job = dict(id=job_id, state="succeeded", progress=100, frameCount=135, target="TrES-3 b",
               observedAt="2026-11-02", sourceName="frames.zip", createdAt=timestamp, updatedAt=timestamp,
               quality={}, artifacts=[
                   dict(kind="report", name="example.txt", path="output/example.txt", sha256="a"*64, size=111),
                   dict(kind="plot", name="example.png", path="output/example.png", size=100),
               ])
    checks, uploads, errors = [], [], []

    def intercept(route):
        request = route.request
        url = urlsplit(request.url)
        if f"{url.scheme}://{url.netloc}" != origin:
            return route.abort()
        if request.method == "GET" and (url.path == path or url.path.startswith("/_next/static/")):
            return route.continue_()
        if url.path == f"/api/jobs/{job_id}/submit" and request.method == "POST":
            uploads.append(request.post_data_json)
            job["submission"] = dict(state="submitted", attemptId=str(uuid4()), attemptedAt=timestamp,
                                     submittedAt=timestamp, message="Test receipt confirmed",
                                     receiptUrl="https://apps.aavso.org/exosite/g/11111")
        elif request.method != "GET":
            errors.append(f"Unexpected {request.method} {url.path}")
            return route.abort()
        if url.path == "/api/aavso/connection":
            if url.query == "preload=1":
                return route.fulfill(json=dict(connected=False, state="disconnected"))
            checks.append(request.method)
            if len(checks) <= 2:
                return route.fulfill(json=dict(connected=False, state="connecting", percent=50, message="Connecting to AAVSO"))
            return route.fulfill(json=dict(connected=True, state="connected", observerCode="TEST"))
        if url.path.endswith(".png"):
            pixel = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFAAH/VscvDQAAAABJRU5ErkJggg=="
            return route.fulfill(content_type="image/png", body=base64.b64decode(pixel))
        if url.path.endswith("/transit-model"):
            return route.fulfill(status=404, json={"error": "No test model"})
        data = {"/api/auth/session": dict(user=user), "/api/jobs": dict(jobs=[job]),
                "/api/gallery": dict(contributions=[])}
        return route.fulfill(json=data.get(url.path, dict(job=job) if url.path.startswith(f"/api/jobs/{job_id}") else {}))

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(service_workers="block")
        page.route("**/*", intercept)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(origin + path, wait_until="domcontentloaded")
        page.get_by_role("button", name="Submit with AAVSO").click(timeout=15000)
        page.get_by_role("link", name="View AAVSO record").wait_for(timeout=10000)
        assert not errors, errors
        assert checks == ["GET"]*3, checks
        assert uploads == [dict(consent=True, check=False, reportSha256="a"*64)], uploads
        browser.close()
        print("Passed two pending connection checks, then one confirmed connection and one simulated upload.")


if __name__ == "__main__":
    check(sys.argv[1].rstrip("/"))
