from __future__ import annotations

import asyncio
import logging
import os
import re
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import urljoin, urlparse

from playwright.async_api import Browser, BrowserContext, Error as PlaywrightError, Locator, Page, Route, TimeoutError as PlaywrightTimeoutError

from .models import SubmissionRequest, SubmissionResponse, SubmissionStatus
from .selection import SelectOption, choose_option
from .timing import stage

AAVSO_SUBMIT_URL = "https://apps.aavso.org/exosite/submit"
AAVSO_SETTINGS_URL = "https://apps.aavso.org/v2/accounts/settings/"
AAVSO_EXOSITE_LOGIN_URL = "https://apps.aavso.org/accounts/login/?next=/exosite/submit"
AAVSO_DELETE_URL = "https://apps.aavso.org/exosite/del/{}"
ALLOWED_NAVIGATION_HOSTS = {"apps.aavso.org", "auth.aavso.org"}
ALLOWED_RESOURCE_HOSTS = {
    "aavso.org",
    "apps.aavso.org",
    "auth.aavso.org",
    "cdn.aavso.org",
    "www.aavso.org",
    "cdn.auth0.com",
    "code.jquery.com",
    "cdn.jsdelivr.net",
    "unpkg.com",
    "challenges.cloudflare.com",
    "www.recaptcha.net",
    "www.gstatic.com",
    "js.hcaptcha.com",
    "newassets.hcaptcha.com",
}
MAX_REPORT_BYTES = 8 * 1024 * 1024
MAX_IMAGE_BYTES = 25 * 1024 * 1024
MAX_TOTAL_BYTES = 48 * 1024 * 1024
ProgressReporter = Callable[[int, str], None]


def report_progress(reporter: ProgressReporter | None, percent: int, message: str) -> None:
    if reporter:
        reporter(percent, message)


class SubmissionError(Exception):
    def __init__(self, status: SubmissionStatus, message: str):
        super().__init__(message)
        self.status = status
        self.public_message = message


def validation_reason(messages: list[str]) -> str:
    """Bound portal validation text without returning raw page HTML."""
    messages = list(dict.fromkeys(re.sub(r"[\s\x00-\x1f]+", " ", message).strip() for message in messages))
    return "; ".join(message for message in messages if message)[:400]


async def invalid_field_labels(control: Locator) -> str:
    labels = await control.evaluate_all("""elements => elements.map(element =>
        element.labels?.[0]?.innerText || element.getAttribute('aria-label') || element.name || 'Required field')""")
    return validation_reason(labels)


def artifact_path(work_root: Path, job_id: str, relative: str, *, max_bytes: int) -> Path:
    job_root = (work_root / job_id).resolve()
    path = (job_root / relative).resolve()
    if path != job_root and job_root not in path.parents:
        raise SubmissionError(SubmissionStatus.REJECTED, "A submission artifact was rejected.")
    if not path.is_file():
        raise SubmissionError(SubmissionStatus.REJECTED, "A submission artifact is missing.")
    if path.stat().st_size > max_bytes:
        raise SubmissionError(SubmissionStatus.REJECTED, "A submission artifact is too large.")
    return path


def submission_package(request: SubmissionRequest, work_root: Path) -> tuple[Path, list[Path]]:
    report = artifact_path(work_root, str(request.job_id), request.report_path, max_bytes=MAX_REPORT_BYTES)
    images = [artifact_path(work_root, str(request.job_id), relative, max_bytes=MAX_IMAGE_BYTES) for relative in request.image_paths]
    if report.stat().st_size + sum(image.stat().st_size for image in images) > MAX_TOTAL_BYTES:
        raise SubmissionError(SubmissionStatus.REJECTED, "The submission package is too large.")
    try:
        text = report.read_text(encoding="utf-8-sig")
    except UnicodeError as exc:
        raise SubmissionError(SubmissionStatus.REJECTED, "The report is not a readable AAVSO text file.") from exc
    code = re.findall(r"^\s*#OBSCODE\s*=\s*([^\r\n]+)", text, re.M)
    if request.observer_code and (len(code) != 1 or code[0].strip().upper() != request.observer_code.upper()):
        raise SubmissionError(SubmissionStatus.REJECTED, "The report's observer code does not match your connected AAVSO account. Reduce it with this account before submitting.")
    return report, images


def safe_receipt_url(value: str | None) -> str | None:
    if not value:
        return None
    parsed = urlparse(value)
    if parsed.scheme == "https" and parsed.hostname in {"apps.aavso.org", "app.aavso.org"}:
        return value
    return None


async def read_options(locator: Locator) -> list[SelectOption]:
    return [
        SelectOption(value=str(item.get("value") or ""), label=str(item.get("label") or ""))
        for item in await locator.locator("option").evaluate_all(
            "options => options.filter(option => !option.disabled).map(option => ({ value: option.value, label: option.textContent || '' }))"
        )
    ]


async def select_setup(
    locator: Locator,
    *,
    kind: str,
    preferred_id: str | None,
    labels: list[str],
) -> None:
    options: list[SelectOption] = []
    for _ in range(20):
        options = await read_options(locator)
        if (any(option.value == preferred_id for option in options) if preferred_id else any(option.value for option in options)):
            break
        await asyncio.sleep(0.25)
    choice = choose_option(options, preferred_id=preferred_id, labels=labels)
    if not choice:
        raise SubmissionError(
            SubmissionStatus.SETUP_MISMATCH,
            f"Exoplanet World could not identify the matching AAVSO {kind}.",
        )
    await locator.select_option(choice.value)


async def visible(locator: Locator) -> bool:
    try:
        return await locator.first.is_visible(timeout=250)
    except PlaywrightTimeoutError:
        return False


async def require_aavso_navigation(page: Page) -> None:
    hostname = urlparse(page.url).hostname
    if hostname not in ALLOWED_NAVIGATION_HOSTS:
        raise SubmissionError(SubmissionStatus.REJECTED, "AAVSO redirected to an unexpected site.")


async def restrict_browser_network(context: BrowserContext) -> None:
    async def guard(route: Route) -> None:
        parsed = urlparse(route.request.url)
        hostname = parsed.hostname or ""
        allowed = parsed.scheme in {"data", "blob"} or (
            parsed.scheme == "https"
            and (
                hostname in ALLOWED_RESOURCE_HOSTS
                or (hostname in {"www.google.com", "recaptcha.google.com"} and parsed.path.startswith("/recaptcha/"))
                or hostname.endswith(".auth0.com")
                or hostname.endswith(".hcaptcha.com")
                or hostname.endswith(".arkoselabs.com")
                or hostname.endswith((".sdk.awswaf.com", ".token.awswaf.com", ".captcha.awswaf.com"))
            )
        )
        if allowed:
            await route.continue_()
        else:
            await route.abort("blockedbyclient")

    await context.route("**/*", guard)


async def goto_aavso(page: Page, url: str, **kwargs):
    from .verification import verify_if_needed
    response = await page.goto(url, **kwargs)
    await verify_if_needed(page)
    return response


def at_account_settings(url: str) -> bool:
    location = urlparse(url)
    return location.hostname == "apps.aavso.org" and location.path.rstrip("/") == "/v2/accounts/settings"


async def account_settings_ready(page: Page) -> bool:
    return at_account_settings(page.url) and bool(await page.locator('a[href$="/v2/accounts/settings/sites/"]').count())


@stage("sign_in")
async def authenticate(
    page: Page,
    username: str,
    password: str,
    progress: ProgressReporter | None = None,
    *, create_account: bool = False, account_rounds: int = 0,
) -> None:
    report_progress(progress, 22, "Opening AAVSO sign-in")
    # Exosite exposes its upload form to anonymous visitors too. Authenticate
    # through the protected account portal; its API then verifies ownership.
    response = await goto_aavso(page, AAVSO_SETTINGS_URL, wait_until="domcontentloaded", timeout=30_000)
    await require_aavso_navigation(page)
    from .verification import account_step, has_verification_gate, verify_if_needed
    if await account_settings_ready(page):
        return

    async def owner_finishes_account() -> bool:
        """The emailed link and AAVSO's own profile form are the person's to complete; then sign in from the same browser."""
        if account_rounds >= 3 or not await account_step(page):
            return False
        if await account_settings_ready(page):
            await require_aavso_navigation(page)
            return True
        await authenticate(page, username, password, progress, account_rounds=account_rounds + 1)
        return True
    if not response or (response.status >= 400 and not await page.locator('a[href^="/accounts/login/"]').count()):
        raise SubmissionError(SubmissionStatus.REJECTED, "AAVSO did not accept the browser session.")
    sign_in = page.locator('a[href^="/accounts/login/"]')
    if await sign_in.count():
        await sign_in.first.click()
        await page.wait_for_load_state("domcontentloaded")
        await verify_if_needed(page)
    report_progress(progress, 30, "Loading secure sign-in")
    await page.wait_for_url(lambda url: urlparse(str(url)).hostname == "auth.aavso.org" or at_account_settings(str(url)), timeout=30_000)
    await require_aavso_navigation(page)
    await verify_if_needed(page)
    if await account_settings_ready(page):
        return

    username_input = page.locator("#username")
    password_input = page.locator("#password")
    await username_input.wait_for(state="visible", timeout=30_000)
    if create_account:
        # AAVSO's sign-up form asks for the same two values the person typed here.
        await page.get_by_role("link", name="Sign up", exact=True).click()
        username_input = page.locator("#email")
        await username_input.wait_for(state="visible", timeout=30_000)
        await require_aavso_navigation(page)
    await username_input.fill(username)
    await password_input.fill(password)
    report_progress(progress, 40, "Creating your AAVSO account" if create_account else "Signing in to AAVSO")

    handled = await verify_if_needed(page)
    if not handled and not has_verification_gate(page) and await visible(page.locator("div[data-captcha-sitekey]")):
        raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "AAVSO requested an interactive security check.")
    if await account_settings_ready(page):
        return

    await page.get_by_role("button", name="Continue", exact=True).click()
    report_progress(progress, 48, "Waiting for AAVSO sign-in")
    waiting_elsewhere = 0
    for step in range(90):
        # Continue can finish the redirect before click() returns.
        if step or not at_account_settings(page.url):
            await asyncio.sleep(0.5)
        await require_aavso_navigation(page)
        if await account_settings_ready(page):
            await page.wait_for_load_state("domcontentloaded")
            report_progress(progress, 55, "AAVSO sign-in complete")
            return
        if await verify_if_needed(page):
            continue
        if not has_verification_gate(page) and await visible(page.locator('input[autocomplete="one-time-code"], input[name="code"]')):
            raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "AAVSO requires an additional verification step.")
        # AAVSO has moved past its sign-in forms without reaching the account: it is waiting for
        # the emailed link, or showing a new member its profile form. An ordinary sign-in gets
        # longer, so a slow redirect is not mistaken for one.
        location = urlparse(page.url)
        waiting_elsewhere = waiting_elsewhere + 1 if not (
            location.hostname == "auth.aavso.org" and location.path.startswith(("/u/signup", "/u/login"))
            or location.path.startswith(("/accounts/login", "/v2/accounts/login")) or at_account_settings(page.url)) else 0
        error_text = " ".join(
            await page.locator("#prompt-alert, [role='alert'], .ulp-error-info.ulp-error").all_inner_texts()
        ).lower()
        # AAVSO's current Auth0 form also renders an unlabelled inline error,
        # without an alert role or the older ulp-error class combination.
        inline_text = (await page.locator("body").inner_text()).lower()
        if create_account:
            # The sign-up page always lists its password rules, so only an alert counts as a password refusal.
            problem = signup_problem(error_text) or signup_problem(inline_text, alerts=False)
            if problem:
                raise problem
        elif any(fragment in error_text for fragment in ("wrong email", "wrong password", "invalid", "incorrect")) or re.search(r"(?:wrong|invalid|incorrect) (?:email|username|password|credentials)", inline_text):
            raise SubmissionError(
                SubmissionStatus.INVALID_CREDENTIALS,
                "Incorrect AAVSO email or password. Check both and try again.",
            )
        # An explicit email step can be handed to the person on the first
        # check. Leave the original grace period for ambiguous redirects.
        email_prompt = waiting_elsewhere and re.search(
            r"(?m)^[ \t]*(?:check|verify|confirm) your email(?: address)?[.!]?[ \t]*$", inline_text)
        if email_prompt or waiting_elsewhere >= (8 if create_account or account_rounds else 24):
            if await owner_finishes_account():
                return
            waiting_elsewhere = 0
    if create_account and not urlparse(page.url).path.startswith("/u/signup") and await owner_finishes_account():
        return
    raise SubmissionError(
        SubmissionStatus.INTERACTION_REQUIRED,
        ("AAVSO did not accept this email or password. Use a longer password that mixes upper and lower case letters, numbers and symbols."
         if urlparse(page.url).path.startswith("/u/signup") else
         "AAVSO needs one more step to finish the new account. Check your email for a message from AAVSO, then sign in here.")
        if create_account else "AAVSO did not finish signing in. Try again.",
    )


def signup_problem(text: str, *, alerts: bool = True) -> SubmissionError | None:
    """AAVSO's refusal of a new account, from lower-cased alert text or, with `alerts` off, the whole page."""
    if re.search(r"already (?:exists|registered|in use|taken|signed up)|user (?:already )?exists", text):
        return SubmissionError(SubmissionStatus.INVALID_CREDENTIALS, "An AAVSO account already uses this email. Sign in instead.")
    if re.search(r"email (?:address )?is (?:not valid|invalid)|(?:not a |in)valid email", text):
        return SubmissionError(SubmissionStatus.INVALID_CREDENTIALS, "AAVSO did not accept this email address.")
    if alerts and re.search(r"password (?:is )?too (?:weak|common|short)|password (?:must|should) |passwords? (?:that )?contains? ", text):
        return SubmissionError(SubmissionStatus.INVALID_CREDENTIALS,
                               "AAVSO did not accept this password. Use a longer one that mixes upper and lower case letters, numbers and symbols.")
    return None


async def delete_record(page: Page, record: int, *, credentials: dict[str, str] | None = None,
                        renew_login: Callable[[], Awaitable[None]] | None = None,
                        progress: ProgressReporter | None = None) -> None:
    """Follow Exosite's own Delete link for one of the signed-in observer's records.

    Exosite's search list gives each of the observer's records `<a href="del/N">Delete</a>`
    behind a browser confirmation. The caller confirms with the person, checks that
    record N holds this observation's report, and searches again afterwards.
    """
    report_progress(progress, 45, "Opening AAVSO's exoplanet database")
    await goto_aavso(page, AAVSO_SUBMIT_URL, wait_until="domcontentloaded", timeout=30_000)
    await require_aavso_navigation(page)
    if await page.locator('a[href^="/accounts/login/"]').count():
        report_progress(progress, 50, "Finishing AAVSO sign-in")
        if renew_login:
            await renew_login()
        else:
            await goto_aavso(page, AAVSO_EXOSITE_LOGIN_URL, wait_until="domcontentloaded", timeout=30_000)
            await require_aavso_navigation(page)
            await finish_exosite_sign_in(page, credentials)
        if await page.locator('a[href^="/accounts/login/"]').count():
            raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "Reconnect AAVSO before withdrawing.")
    report_progress(progress, 70, "Deleting the AAVSO record")
    await goto_aavso(page, AAVSO_DELETE_URL.format(int(record)), wait_until="domcontentloaded", timeout=30_000)
    await require_aavso_navigation(page)


async def find_receipt(page: Page) -> str | None:
    match = re.fullmatch(r"/exosite/(?:g|d)/(\d+)/?", urlparse(page.url).path)
    if match:
        return safe_receipt_url(page.url)
    record = page.locator("a[href*='/exosite/g/']").first
    if await record.count():
        href = await record.get_attribute("href")
        return safe_receipt_url(urljoin(page.url, href or ""))
    return None


async def finish_exosite_sign_in(page: Page, credentials: dict[str, str] | None = None) -> None:
    from .verification import verify_if_needed
    # Django/allauth can pause at its same-origin POST confirmation form.
    # Its inline auto-submit script is not guaranteed to run (for example CSP).
    # Clicking this specific login control completes SSO, never the data upload.
    confirmed = False
    signed_in = False
    for _ in range(90):
        await require_aavso_navigation(page)
        location = urlparse(page.url)
        if location.hostname == "apps.aavso.org" and location.path.rstrip("/") == "/exosite/submit":
            return
        if location.hostname == "apps.aavso.org" and location.path.startswith("/v2/error/"):
            raise SubmissionError(SubmissionStatus.REJECTED,
                                  "AAVSO returned a sign-in error before upload. No report was submitted. Try again later.")
        if await verify_if_needed(page):
            continue
        if location.hostname == "auth.aavso.org" and await visible(page.locator("#username")):
            if not credentials:
                raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED,
                                      "AAVSO’s submission login expired. Reconnect AAVSO to continue.")
            if not signed_in:
                await page.locator("#username").fill(credentials["username"])
                await page.locator("#password").fill(credentials["password"])
                await page.get_by_role("button", name="Continue", exact=True).click()
                signed_in = True
                continue
            text = (await page.locator("body").inner_text()).lower()
            if re.search(r"(?:wrong|invalid|incorrect) (?:email|username|password|credentials)", text):
                raise SubmissionError(SubmissionStatus.INVALID_CREDENTIALS,
                                      "Incorrect AAVSO email or password. Reconnect AAVSO and try again.")
        if (not confirmed and location.hostname == "apps.aavso.org"
                and location.path.rstrip("/") == "/accounts/auth0/login"):
            button = page.locator('form#oauth2Form[method="POST" i] button[type="submit"]')
            if await visible(button):
                confirmed = True
                try:
                    await button.click(timeout=3000)
                except PlaywrightTimeoutError:
                    # The page's auto-submit can win the race with our click.
                    pass
                continue
        await asyncio.sleep(0.5)
    raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED,
                          "AAVSO did not finish submission sign-in. Reconnect AAVSO and try again.")


@stage("form")
async def submit_form(
    page: Page,
    request: SubmissionRequest,
    report: Path,
    images: list[Path],
    progress: ProgressReporter | None = None,
    *, credentials: dict[str, str] | None = None,
    on_complete: Callable[[str], None] | None = None,
    on_authenticated: Callable[[], Awaitable[None]] | None = None,
    renew_login: Callable[[], Awaitable[None]] | None = None,
) -> SubmissionResponse:
    report_progress(progress, 60, "Loading submission form")
    await goto_aavso(page, AAVSO_SUBMIT_URL, wait_until="domcontentloaded", timeout=30_000)
    await require_aavso_navigation(page)
    if await page.locator('a[href^="/accounts/login/"]').count():
        # The account portal and Exosite use different application sessions.
        # Use the normal Exosite login route to complete SSO in this context.
        report_progress(progress, 60, "Finishing AAVSO submission sign-in")
        if renew_login:
            await renew_login()
        else:
            await goto_aavso(page, AAVSO_EXOSITE_LOGIN_URL, wait_until="domcontentloaded", timeout=30_000)
            await require_aavso_navigation(page)
            await finish_exosite_sign_in(page, credentials)
        if await page.locator('a[href^="/accounts/login/"]').count():
            raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "Reconnect AAVSO before submitting.")

    form = page.locator("form[enctype='multipart/form-data']")
    site = page.locator("#id_site")
    equipment = page.locator("#id_equipment")
    await form.wait_for(state="visible", timeout=20_000)
    if on_authenticated:
        await on_authenticated()
    report_progress(progress, 67, "Selecting observing site")
    await select_setup(
        site,
        kind="site",
        preferred_id=request.site_id,
        labels=[request.observatory, request.telescope],
    )
    report_progress(progress, 73, "Selecting equipment")
    await select_setup(
        equipment,
        kind="equipment",
        preferred_id=request.equipment_id,
        labels=[request.equipment_name or "", request.telescope, request.observatory],
    )

    if on_complete:
        on_complete("Selected the site and equipment on the submission form")
    total_files = 1 + len(images)
    report_progress(progress, 80, f"Attaching EXOTIC report · 0 of {total_files} files attached")
    await page.locator("#id_report").set_input_files(str(report))
    report_progress(progress, 82, f"Attaching images · 1 of {total_files} files attached")
    await page.locator("#id_image").set_input_files([str(image) for image in images])
    if on_complete:
        on_complete(f"Attached {total_files} of {total_files} files")
    report_progress(progress, 85, "Validating the submission form")
    await page.locator("input[name='terms']").check()

    previous_receipt = await find_receipt(page)
    invalid = await form.locator("input:invalid,select:invalid,textarea:invalid").count()
    if invalid:
        fields = await invalid_field_labels(form.locator("input:invalid,select:invalid,textarea:invalid"))
        raise SubmissionError(SubmissionStatus.REJECTED, f"Check AAVSO submission fields: {fields}. No results were submitted.")
    status = None
    try:
        report_progress(progress, 88, "Waiting for AAVSO receipt")
        async with stage("upload_response"), page.expect_navigation(wait_until="domcontentloaded", timeout=60_000) as navigation:
            await form.get_by_role("button", name="Submit", exact=True).click()
        response = await navigation.value
        status = response.status if response else None
        await require_aavso_navigation(page)
        from .verification import verify_if_needed
        await verify_if_needed(page)
        error_text = " ".join(await page.locator(".alert-danger, .errorlist").filter(visible=True).all_inner_texts()).strip()
        success_text = " ".join(await page.locator(".alert-success, [role='alert']").filter(visible=True).all_inner_texts()).lower()
        receipt_url = await find_receipt(page)
        new_receipt = bool(receipt_url) and receipt_url != previous_receipt
        # Exosite returns to a fresh upload form with an "Upload Successful" notice.
        success = bool(re.search(r"upload successful|successfully submitted|submission complete|thank you for submitting", success_text))
        if error_text and new_receipt:
            return SubmissionResponse(status=SubmissionStatus.UNCERTAIN,
                message="AAVSO returned conflicting submission results. Check AAVSO before retrying.")
        if error_text:
            return SubmissionResponse(status=SubmissionStatus.REJECTED,
                message=f"AAVSO rejected the submission: {validation_reason([error_text])}")
        if success or new_receipt:
            report_progress(progress, 100, "AAVSO accepted the submission")
            return SubmissionResponse(status=SubmissionStatus.SUBMITTED,
                message="AAVSO accepted the submission.", receipt_url=receipt_url if new_receipt else None)
        if status and 400 <= status < 500:
            # A client error means AAVSO did not process the upload.
            await save_diagnostic(page, request)
            return SubmissionResponse(status=SubmissionStatus.REJECTED,
                message=f"AAVSO refused the upload ({await response_summary(page, status)}). No report was submitted.")
        if urlparse(page.url).path.rstrip("/") == "/exosite/submit" and not success_text:
            # A re-rendered upload form with validation text saved nothing.
            reason = await form_errors(page)
            if reason:
                return SubmissionResponse(status=SubmissionStatus.REJECTED, message=f"AAVSO rejected the submission: {reason}")
    except (PlaywrightTimeoutError, SubmissionError) as exc:
        raise SubmissionError(
            SubmissionStatus.UNCERTAIN,
            "AAVSO did not confirm whether the submission completed.",
        ) from exc

    await save_diagnostic(page, request)
    return SubmissionResponse(
        status=SubmissionStatus.UNCERTAIN,
        message=f"AAVSO did not return a clear submission receipt ({await response_summary(page, status)}).",
    )


async def form_errors(page: Page) -> str:
    """Visible validation text inside a re-rendered upload form, whatever its markup."""
    try:
        texts = await page.locator("form[enctype='multipart/form-data']").evaluate_all("""forms => forms.flatMap(form =>
            [...form.querySelectorAll('[class*="error"], [class*="invalid"], [class*="danger"], [role="alert"]')]
              .filter(element => !element.matches('input, select, textarea') && element.getClientRects().length)
              .map(element => element.innerText.trim()).filter(text => /[A-Za-z]{3}/.test(text)))""")
    except PlaywrightError:
        texts = []
    return validation_reason(texts)


async def response_summary(page: Page, status: int | None = None) -> str:
    """Describe an unclear AAVSO response from its status, address and visible notices only."""
    try:
        notices = await page.locator(".alert, .messages, [role='alert'], h1, h2").filter(visible=True).all_inner_texts()
    except PlaywrightError:
        notices = []
    text = re.sub(r"\s+", " ", " ".join(notices)).strip()
    summary = (f"HTTP {status}, " if status else "") + f"page {urlparse(page.url).path or '/'}"
    return f"{summary}: “{text[:200]}{'…' if len(text) > 200 else ''}”" if text else summary


async def save_diagnostic(page: Page, request: SubmissionRequest) -> None:
    """Keep a private screenshot of an unclear AAVSO response for the operator; never affects the outcome."""
    from .session_storage import root
    try:
        image = await page.screenshot(type="jpeg", quality=70, full_page=True, mask=[page.locator('input[type="password"]')])
        directory = root().parent / "submission-diagnostics"
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = directory / f"{request.job_id}-{request.attempt_id}.jpg"
        with open(path, "wb", opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
            file.write(image)
        for old in sorted(directory.glob("*.jpg"), key=lambda item: item.stat().st_mtime)[:-20]:
            old.unlink(missing_ok=True)
        logging.getLogger(__name__).warning("Saved the unclear AAVSO response for job %s as %s", request.job_id, path.name)
    except Exception:
        logging.getLogger(__name__).warning("Could not save the unclear AAVSO response for job %s", request.job_id)


async def launch_browser(playwright) -> Browser:
    return await playwright.chromium.launch(
        headless=True,
        args=["--disable-dev-shm-usage"],
    )
