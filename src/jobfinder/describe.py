"""Gets each posting's description text.

fetch(posting) handles one posting. It downloads the posting's page and reads the
description from it in two ways, best first:

1. the page's JobPosting JSON-LD block: structured data job sites include for Google
   Jobs, whose `description` field is the company's own description;
2. trafilatura's guess at the page's main text.

If neither gives enough text (usually a page built with JavaScript), it loads the page
in headless Chromium with Playwright and reads the rendered page the same two ways.
It returns the text and how it got it (fetch_method). The text is never stored: the
caller passes it straight to scoring.

Normal page problems (a 404, a timeout, a page that won't load) don't raise: they end
up as fetch_method "failed", and the posting is still scored with what there is.
Only real bugs, or a browser that can't start at all (our setup is broken), raise.

The browser starts the first time a posting needs it and stays open for the rest of
the run, so call close() at the end.
"""

import html as html_lib
import http.client
import json
import logging
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import trafilatura
from playwright.sync_api import Browser, BrowserContext, Playwright, Route, sync_playwright
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from jobfinder.models import Posting

log = logging.getLogger(__name__)

FetchMethod = Literal["plain", "playwright", "failed"]

# Less text than this means we don't have the description yet (try the next way).
# JSON-LD is the company's own description, so a short one is most likely a short
# posting. trafilatura is guessing at the main text, and its wrong guesses (banners,
# a CAPTCHA, part of the page) were all under ~800 chars in testing, while real
# descriptions were 2,000+.
MIN_CHARS_JSONLD = 300
MIN_CHARS_EXTRACTED = 1000
TIMEOUT_SECONDS = 20  # plain download
MAX_BYTES = 5_000_000  # a job page is never this big; stop reading if one is
BROWSER_TIMEOUT_MS = 30_000  # loading the page in the browser
SETTLE_MS = 15_000  # then wait at most this long for the page to stop loading things
MIN_GAP_SECONDS = 3.0  # politeness: at least this long between two page requests

# Job sites often block anything that doesn't look like a browser, so job pages get a
# normal Chrome User-Agent. (GitHub doesn't care: simplify.py sends an honest bot one.)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Some sources link to the application form instead of the posting. On these sites
# the posting itself is the same link with the last path part removed.
APPLY_SUFFIXES = {
    "jobs.lever.co": "/apply",  # .../<company>/<id>/apply
    "jobs.ashbyhq.com": "/application",  # .../<company>/<id>/application?embed=true
    "apply.workable.com": "/apply",  # .../<company>/j/<id>/apply
}
DROP_PARAMS = {"embed"}  # Ashby's ?embed=true shows the form without the page around it

# Hosts where the plain download never gets the page: it's either blocked by a bot
# check or an empty shell that JavaScript fills in. These go straight to the browser.
NO_PLAIN_HOSTS = (
    ".myworkdayjobs.com",  # Workday: Cloudflare check (429), or an empty shell
)

# Hosts where we know which element holds the description: the browser stops waiting
# as soon as it appears, instead of waiting for the page to go quiet.
DESCRIPTION_SELECTORS = {
    ".myworkdayjobs.com": '[data-automation-id="jobPostingDescription"]',  # Workday
}


# Hosts whose JSON-LD description is often incomplete: read the page text
# (trafilatura) first there, and JSON-LD only if that's not enough.
PAGE_TEXT_FIRST_HOSTS = (
    ".oraclecloud.com",  # Oracle: JSON-LD can stop before the qualifications
)


# Job-site hosts whose pages companies embed in their own careers page (an iframe:
# a page inside a page). The browser reads an embedded window only if it comes
# from one of these, and then prefers it to the outer page. Other embedded windows
# (videos, cookie popups, chat widgets, maps) are ignored.
EMBEDDED_JOB_HOSTS = (
    "greenhouse.io",  # ?gh_jid= links (Gruve, Rubrik, X…)
    "lever.co",
    "ashbyhq.com",
    "myworkdayjobs.com",
    "icims.com",
    "smartrecruiters.com",
    "workable.com",
    "jobvite.com",
    "bamboohr.com",
    "applytojob.com",
)


def _host(url: str) -> str:
    return urlsplit(url).hostname or ""


def _is_embedded_job_host(url: str) -> bool:
    host = _host(url)
    return any(host == h or host.endswith("." + h) for h in EMBEDDED_JOB_HOSTS)


# Link parameters that mean the job is shown in an embedded window on the company's
# own page. The plain download can't see that window, and the outer page's text can
# pass the length check while being only menus (DeciBio) or a cookie banner (Gruve).
# So from the plain download only JSON-LD counts (Formlabs has it); otherwise the
# browser reads the embedded window. Not skipping plain altogether: Formlabs'
# embedded window is only the application form, its JSON-LD has the job.
EMBED_PARAMS = (
    "gh_jid",  # Greenhouse job embedded in a company's careers page
)


def _skips_plain(url: str) -> bool:
    return _host(url).endswith(NO_PLAIN_HOSTS)


def _is_embed_link(url: str) -> bool:
    params = {k for k, _ in parse_qsl(urlsplit(url).query)}
    return any(p in params for p in EMBED_PARAMS)


def _description_selector(url: str) -> str | None:
    host = _host(url)
    return next((sel for suffix, sel in DESCRIPTION_SELECTORS.items() if host.endswith(suffix)), None)


@dataclass
class Reading:
    """The description read from one page's HTML."""

    text: str = ""
    source: str = ""  # "json-ld" or "trafilatura" ("" = nothing found)
    enough: bool = False  # long enough to stop here


@dataclass
class PageResult:
    """Everything one fetch found out. fetch() only returns text and method;
    fetch-test uses the rest to show what happened."""

    url: str  # the page actually fetched (after posting_page_url)
    text: str  # the best text found
    method: FetchMethod
    source: str = ""  # where `text` came from: "json-ld" or "trafilatura"
    plain_skipped: bool = False  # host in NO_PLAIN_HOSTS: went straight to the browser
    plain_html: str | None = None
    plain: Reading = field(default_factory=Reading)
    plain_error: str | None = None
    rendered_html: str | None = None
    rendered: Reading = field(default_factory=Reading)
    rendered_error: str | None = None
    rendered_frame: str | None = None  # embedded window the text came from, if any


# ---------- Which page to fetch ----------


def posting_page_url(url: str) -> str:
    """Turn an application-form link into the posting's own page, on sites where the
    two differ only by the last path part. Every other link comes back unchanged.

    Only changes what gets downloaded: the link saved in the DB stays as it was.
    """
    parts = urlsplit(url)
    suffix = APPLY_SUFFIXES.get(parts.hostname or "")
    if suffix is None:
        return url
    path = parts.path.rstrip("/")
    if path.endswith(suffix):
        path = path[: -len(suffix)]
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in DROP_PARAMS])
    return urlunsplit((parts.scheme, parts.netloc, path, query, ""))


# ---------- Being polite ----------

_last_request = 0.0


def _wait_turn() -> None:
    """Sleep only if the last page request was less than MIN_GAP_SECONDS ago. In a
    real run, scoring and posting take longer than that, so this never waits."""
    global _last_request
    wait = MIN_GAP_SECONDS - (time.monotonic() - _last_request)
    if wait > 0:
        time.sleep(wait)
    _last_request = time.monotonic()


# ---------- Reading the description out of a page ----------


_JSONLD_BLOCKS = re.compile(
    r"<script[^>]*type\s*=\s*[\"']application/ld\+json[\"'][^>]*>(.*?)</script>", re.S | re.I
)


def _find_jobposting(data: object) -> dict | None:
    """Find the JobPosting object in parsed JSON-LD: it can be the block itself, in a
    list, or inside an "@graph" wrapper."""
    if isinstance(data, list):
        return next((found for item in data if (found := _find_jobposting(item))), None)
    if isinstance(data, dict):
        kind = data.get("@type")
        if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
            return data
        return _find_jobposting(data.get("@graph"))
    return None


def _html_to_text(fragment: str) -> str:
    """Turn the description's HTML (<p>, <li>, <br>…) into plain text with line breaks."""
    if "&lt;" in fragment:  # some sites escape the HTML twice
        fragment = html_lib.unescape(fragment)
    fragment = re.sub(r"(?i)<li[^>]*>", "\n- ", fragment)
    fragment = re.sub(r"(?i)<br\s*/?>|</(p|div|li|ul|ol|h[1-6])>", "\n", fragment)
    text = html_lib.unescape(re.sub(r"<[^>]+>", "", fragment))
    lines = (" ".join(line.split()) for line in text.splitlines())
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
    return re.sub(r"\n\n+(?=- )", "\n", text).strip()  # no blank line between list items


# Besides `description`, the schema.org JobPosting standard has these text fields.
# Some sites (Workable, Oracle) keep `description` short and put the requirements
# here, so they're added after it, each under its own heading.
JSONLD_SECTIONS = {
    "responsibilities": "Responsibilities",
    "qualifications": "Qualifications",
    "skills": "Skills",
    "educationRequirements": "Education",
    "experienceRequirements": "Experience",
    "jobBenefits": "Benefits",
}


def _field_text(value: object) -> str:
    """One JobPosting field as plain text. Usually an HTML string; sometimes a list,
    or an object like {"credentialCategory": "bachelor degree"}."""
    if isinstance(value, str):
        return _html_to_text(value)
    if isinstance(value, list):
        return "\n".join(t for item in value if (t := _field_text(item)))
    if isinstance(value, dict):
        for key in ("description", "name", "credentialCategory"):
            if isinstance(value.get(key), str):
                return _html_to_text(value[key])
        if (months := value.get("monthsOfExperience")) is not None:
            return f"{months} months of experience"
    return ""


def _squash(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def _jobposting_text(posting: dict) -> str:
    """The description plus every extra section the posting has. A section already
    contained in the description (some sites repeat it) isn't added again."""
    parts = [_field_text(posting.get("description"))]
    for field_name, heading in JSONLD_SECTIONS.items():
        text = _field_text(posting.get(field_name))
        if text and _squash(text) not in _squash("\n".join(parts)):
            parts.append(f"{heading}:\n{text}")
    return "\n\n".join(p for p in parts if p)


def jsonld_description(html: str) -> str:
    """The job text from the page's JobPosting JSON-LD block (the schema.org standard
    Google Jobs reads), as plain text: `description`, then any of the extra sections
    in JSONLD_SECTIONS. Empty string if the page has none."""
    for block in _JSONLD_BLOCKS.findall(html):
        try:
            data = json.loads(block, strict=False)  # strict=False: allow raw newlines in strings
        except ValueError:
            continue
        posting = _find_jobposting(data)
        if posting and (text := _jobposting_text(posting)):
            return text
    return ""


def read_description(html: str, url: str | None = None) -> Reading:
    """Read the description from a page's HTML: JSON-LD first, then trafilatura
    (the other way round on hosts in PAGE_TEXT_FIRST_HOSTS). If neither is long
    enough, return the longer one, marked not enough."""
    from_jsonld = jsonld_description(html)
    from_page = extract(html, url)
    page_first = url is not None and _host(url).endswith(PAGE_TEXT_FIRST_HOSTS)
    if page_first and len(from_page) >= MIN_CHARS_EXTRACTED:
        return Reading(from_page, "trafilatura", enough=True)
    if len(from_jsonld) >= MIN_CHARS_JSONLD:
        return Reading(from_jsonld, "json-ld", enough=True)
    if len(from_page) >= MIN_CHARS_EXTRACTED:
        return Reading(from_page, "trafilatura", enough=True)
    if not from_jsonld and not from_page:
        return Reading()
    if len(from_jsonld) >= len(from_page):
        return Reading(from_jsonld, "json-ld")
    return Reading(from_page, "trafilatura")


# ---------- Plain download ----------


def _fetch_plain(url: str) -> str:
    """Download the page without running JavaScript. Raises on HTTP errors and timeouts."""
    _wait_turn()
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Accept-Language": "en-CA,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
        body = resp.read(MAX_BYTES)
        charset = resp.headers.get_content_charset() or "utf-8"
    try:
        return body.decode(charset, errors="replace")
    except LookupError:  # the page names a character set Python doesn't know
        return body.decode("utf-8", errors="replace")


def extract(html: str, url: str | None = None) -> str:
    """Pull the main text out of a page's HTML. Empty string if there's nothing."""
    text = (trafilatura.extract(html, url=url, include_comments=False, include_tables=True, favor_recall=True) or "").strip()
    # Some JavaScript pages (Eightfold) ship their data as a big JSON blob, and
    # trafilatura takes it for the main text. That's not a description: treat it as
    # nothing, so the browser gets a turn.
    if text.startswith(("{", "[")):
        log.debug("extracted text is JSON, not a description: %s", url)
        return ""
    return text


# ---------- Playwright fallback ----------

_playwright: Playwright | None = None
_browser: Browser | None = None
_context: BrowserContext | None = None


def _get_context() -> BrowserContext:
    """Start headless Chromium the first time it's needed, with one session (context)
    for the whole run. Keeping the session keeps its cookies, like a normal browser:
    once a site's bot check has passed, the next pages from that site load without
    a new check. If the browser can't start, that's our setup, not the posting, so
    the error is raised."""
    global _playwright, _browser, _context
    if _context is None:
        log.info("starting headless Chromium")
        _playwright = sync_playwright().start()
        _browser = _playwright.chromium.launch()
        _context = _browser.new_context(user_agent=USER_AGENT, locale="en-CA")
        _context.route("**/*", _skip_heavy)
    return _context


def _skip_heavy(route: Route) -> None:
    """Don't download images, fonts or video: faster, and lighter on the site."""
    if route.request.resource_type in {"image", "font", "media"}:
        route.abort()
    else:
        route.continue_()


def _fetch_rendered(url: str) -> tuple[str, list[tuple[str, str]]]:
    """Load the page in the browser, let its JavaScript run, and return its HTML,
    plus (url, HTML) for each embedded window from a job-site host."""
    context = _get_context()
    _wait_turn()
    page = context.new_page()
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=BROWSER_TIMEOUT_MS)
        selector = _description_selector(url)
        try:
            if selector:
                # We know where the description goes: stop as soon as it's there.
                page.wait_for_selector(selector, timeout=SETTLE_MS)
            else:
                # "networkidle" = nothing loaded for 0.5 s: the JavaScript has
                # filled the page in.
                page.wait_for_load_state("networkidle", timeout=SETTLE_MS)
        except PlaywrightTimeout:
            # Some pages never go quiet, or the description never shows (a closed
            # job, a bot check). Use what's there.
            log.debug("gave up waiting, using what loaded: %s", url)
        frames = []
        for frame in page.frames[1:]:  # [0] is the page itself
            if _is_embedded_job_host(frame.url):
                try:
                    frames.append((frame.url, frame.content()))
                except PlaywrightError:  # the window went away while we read it
                    log.debug("couldn't read embedded window %s", frame.url)
        return page.content(), frames
    finally:
        page.close()


def close() -> None:
    """Shut the browser down, if it was started. Call once at the end of a run."""
    global _playwright, _browser, _context
    _context = None  # closed along with the browser
    if _browser is not None:
        _browser.close()
        _browser = None
    if _playwright is not None:
        _playwright.stop()
        _playwright = None


# ---------- One posting ----------


def fetch_url(url: str, use_browser: bool = True) -> PageResult:
    """Get the description text for one link, with every detail of how it went."""
    page_url = posting_page_url(url)
    r = PageResult(url=page_url, text="", method="failed")

    # Without a browser to fall back on, try plain even where it never works.
    r.plain_skipped = use_browser and _skips_plain(page_url)
    if not r.plain_skipped:
        try:
            r.plain_html = _fetch_plain(page_url)
            r.plain = read_description(r.plain_html, page_url)
        except urllib.error.HTTPError as err:
            r.plain_error = f"HTTP {err.code}"
        except (urllib.error.URLError, http.client.HTTPException, OSError) as err:
            # URLError: unreachable. HTTPException: the site broke the HTTP exchange,
            # e.g. cut the page off partway (IncompleteRead, seen on TikTok).
            # OSError: timeouts and dropped connections.
            r.plain_error = f"{type(err).__name__}: {str(err)[:200]}"

    if r.plain.enough and r.plain.source == "trafilatura" and _is_embed_link(page_url):
        r.plain.enough = False  # the outer page's text, not the embedded job (EMBED_PARAMS)
    if r.plain.enough:
        r.text, r.source, r.method = r.plain.text, r.plain.source, "plain"
        return r

    # 404/410: the job is gone, and a browser would only get the same page.
    gone = r.plain_error in {"HTTP 404", "HTTP 410"}
    if use_browser and not gone:
        try:
            r.rendered_html, frames = _fetch_rendered(page_url)
            r.rendered = read_description(r.rendered_html, page_url)
            # The job inside an embedded job-site window beats the outer page,
            # which may only be the company's cookie banner and marketing (Gruve).
            for frame_url, frame_html in frames:
                reading = read_description(frame_html, frame_url)
                if reading.enough:
                    r.rendered, r.rendered_html, r.rendered_frame = reading, frame_html, frame_url
                    break
        except PlaywrightError as err:
            r.rendered_error = f"{type(err).__name__}: {str(err).splitlines()[0]}"
        if r.rendered.enough:
            r.text, r.source, r.method = r.rendered.text, r.rendered.source, "playwright"
            return r

    # Neither was enough: fetch_method "failed". The text is kept for fetch-test;
    # run() doesn't score it (PLAN.md Step 4).
    best = max(r.plain, r.rendered, key=lambda reading: len(reading.text))
    r.text, r.source = best.text, best.source
    return r


def fetch(posting: Posting) -> tuple[str, FetchMethod]:
    """Get one posting's description text and how it was fetched."""
    r = fetch_url(posting.normalized_url)
    if r.method == "failed":
        log.info(
            "no usable description (%d chars) for %s – %s: plain %s, browser %s",
            len(r.text), posting.company, posting.title,
            r.plain_error or f"{len(r.plain.text)} chars",
            r.rendered_error or f"{len(r.rendered.text)} chars",
        )
    return r.text, r.method
