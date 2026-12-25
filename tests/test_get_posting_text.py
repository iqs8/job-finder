"""Tests for get_posting_text: posting_page_url on real links from Simplify's file, and reading
the description from JSON-LD on saved real pages. No network.

The fixtures are the JSON-LD blocks cut out of real pages (the full pages are
80-570 KB). Garmin's also has the store banner trafilatura mistook for the job.
"""

import http.client
import io
import json
import socket
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from jobfinder import get_posting_text
from jobfinder.get_posting_text import (
    MIN_CHARS_EXTRACTED,
    jsonld_description,
    posting_page_url,
    read_description,
)

FIXTURES = Path(__file__).parent / "fixtures"
GARMIN = (FIXTURES / "jsonld_garmin.html").read_text()
ASHBY = (FIXTURES / "jsonld_ashby.html").read_text()
WORKABLE = (FIXTURES / "jsonld_workable.html").read_text()


def _page(data: object) -> str:
    return f'<html><head><script type="application/ld+json">{json.dumps(data)}</script></head></html>'


# ---------- JSON-LD ----------


def test_garmin_reads_the_job_not_the_banner() -> None:
    r = read_description(GARMIN)
    assert r.source == "json-ld" and r.enough
    assert "Engineering Technician" in r.text
    assert "lowest prices" not in r.text


def test_ashby_description_is_plain_text() -> None:
    text = jsonld_description(ASHBY)
    assert len(text) > 1000
    assert "<" not in text and "&amp;" not in text  # tags stripped, entities decoded


def test_list_items_become_dashes() -> None:
    text = jsonld_description(_page({"@type": "JobPosting", "description": "<p>You will:</p><ul><li>Build</li><li>Test</li></ul>"}))
    assert text == "You will:\n- Build\n- Test"


@pytest.mark.parametrize(
    "data",
    [
        [{"@type": "Organization"}, {"@type": "JobPosting", "description": "Write code."}],  # in a list
        {"@graph": [{"@type": "WebPage"}, {"@type": "JobPosting", "description": "Write code."}]},  # in @graph
        {"@type": ["JobPosting"], "description": "Write code."},  # @type as a list
        {"@type": "JobPosting", "description": "&lt;p&gt;Write code.&lt;/p&gt;"},  # HTML escaped twice
    ],
)
def test_jobposting_found_wherever_it_sits(data: object) -> None:
    assert jsonld_description(_page(data)) == "Write code."


def test_no_or_broken_jsonld_gives_nothing() -> None:
    assert jsonld_description("<html><body><p>Hi</p></body></html>") == ""
    assert jsonld_description('<script type="application/ld+json">{not json</script>') == ""
    assert jsonld_description(_page({"@type": "Organization", "description": "A company."})) == ""


def test_extra_sections_are_added_with_headings() -> None:
    text = jsonld_description(_page({
        "@type": "JobPosting",
        "description": "<p>Build tools.</p>",
        "qualifications": "<ul><li>Python</li><li>SQL</li></ul>",
        "educationRequirements": {"@type": "EducationalOccupationalCredential", "credentialCategory": "bachelor degree"},
        "experienceRequirements": {"monthsOfExperience": 0},
        "jobBenefits": ["Health", "<b>Pension</b>"],
    }))
    assert text == (
        "Build tools.\n\nQualifications:\n- Python\n- SQL\n\nEducation:\nbachelor degree"
        "\n\nExperience:\n0 months of experience\n\nBenefits:\nHealth\nPension"
    )


def test_sections_already_in_the_description_are_not_repeated() -> None:
    """Real Workable block: responsibilities, qualifications and benefits are all
    also inside its description, so nothing is added twice."""
    text = jsonld_description(WORKABLE)
    assert "BS in Computer Science" in text and "Salary range" in text
    assert text.count("BS in Computer Science") == 1
    assert "\nQualifications:\n" not in text and "\nBenefits:\n" not in text


def test_page_text_first_on_hosts_with_incomplete_jsonld() -> None:
    jsonld = {"@type": "JobPosting", "description": "Duties only. " * 40}  # ~520 chars: enough
    article = "<article>" + "<p>Duties and the qualifications too, all of it here.</p>" * 30 + "</article>"
    html = _page(jsonld).replace("</html>", f"<body>{article}</body></html>")
    assert read_description(html, "https://hdhl.fa.us6.oraclecloud.com/job/1").source == "trafilatura"
    assert read_description(html, "https://jobs.lever.co/x/1").source == "json-ld"


def test_short_jsonld_falls_back_to_trafilatura() -> None:
    """A short JSON-LD description isn't enough; with no better page text it's still
    returned, marked not enough, so the browser gets a turn."""
    r = read_description(_page({"@type": "JobPosting", "description": "Write code."}))
    assert r.text == "Write code." and r.source == "json-ld" and not r.enough


def test_page_text_needs_the_higher_limit() -> None:
    body = "<p>" + "word " * 150 + "</p>"  # ~750 chars: enough for JSON-LD, not for trafilatura
    r = read_description(f"<html><body><article>{body}</article></body></html>")
    assert len(r.text) < MIN_CHARS_EXTRACTED and not r.enough


# ---------- A broken download never stops the run ----------


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://x", code, "msg", {}, None)  # type: ignore[arg-type]


def _broken_plain(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    def broken(url: str) -> str:
        raise error

    monkeypatch.setattr(get_posting_text, "_fetch_plain", broken)


@pytest.mark.parametrize(
    "error",
    [
        http.client.IncompleteRead(b"<html>half a page"),  # the site cut the page off (TikTok)
        http.client.RemoteDisconnected("closed"),  # the site hung up
        TimeoutError("timed out"),
        urllib.error.URLError(TimeoutError("timed out")),
        urllib.error.URLError(ConnectionRefusedError("refused")),
        urllib.error.URLError(socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")),  # DNS blip
        _http_error(503),
        _http_error(429),
    ],
)
def test_site_down_for_now_means_retry_later(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    """Not a crash, and not given up on: the next run tries again."""
    _broken_plain(monkeypatch, error)
    r = get_posting_text.fetch_url("https://example.com/job/1", use_browser=False)
    assert r.retry_later and r.plain_error and r.text == ""


@pytest.mark.parametrize(
    "error",
    [
        _http_error(403),  # blocked
        _http_error(404),  # gone
        _http_error(410),
        urllib.error.URLError(socket.gaierror(socket.EAI_NONAME, "Name or service not known")),  # domain is gone
    ],
)
def test_blocked_or_gone_means_failed(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    _broken_plain(monkeypatch, error)
    r = get_posting_text.fetch_url("https://example.com/job/1", use_browser=False)
    assert r.method == "failed" and r.retry_later is None


def test_fetch_raises_site_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """fetch() (what run() calls) turns "retry later" into SiteUnavailable."""
    down = get_posting_text.PageResult(url="https://example.com/job/1", text="", method="failed", retry_later="plain download: HTTP 503")
    monkeypatch.setattr(get_posting_text, "fetch_url", lambda url: down)
    posting = get_posting_text.Posting(source="simplify", company="Co", title="Dev", normalized_url="https://example.com/job/1")
    with pytest.raises(get_posting_text.SiteUnavailable):
        get_posting_text.fetch(posting)


# ---------- The browser: broken setup stops the run, page problems don't ----------


class _FakeContext:
    pass


def _browser_page(monkeypatch: pytest.MonkeyPatch, result: object, alive: bool = True) -> None:
    """Plain download blocked (403), so the browser runs and gives `result`
    (a (html, frames, status) tuple, or an exception to raise)."""
    _broken_plain(monkeypatch, _http_error(403))
    monkeypatch.setattr(get_posting_text, "_get_context", lambda: _FakeContext())
    monkeypatch.setattr(get_posting_text, "_browser_alive", lambda: alive)
    monkeypatch.setattr(get_posting_text, "_shut_down_quietly", lambda: None)

    def rendered(url: str) -> object:
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(get_posting_text, "_fetch_rendered", rendered)


def test_browser_that_cannot_start_stops_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """Chromium missing or a Linux library broken: not every posting "failed"."""
    _broken_plain(monkeypatch, _http_error(403))

    class NoBrowser:
        def start(self) -> None:
            raise PlaywrightError("Executable doesn't exist at /home/x/.cache/ms-playwright/chromium")

    monkeypatch.setattr(get_posting_text, "sync_playwright", lambda: NoBrowser())
    with pytest.raises(get_posting_text.BrowserUnavailable):
        get_posting_text.fetch_url("https://example.com/job/1")


def test_browser_crash_stops_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    _browser_page(monkeypatch, PlaywrightError("Target page, context or browser has been closed"), alive=False)
    with pytest.raises(get_posting_text.BrowserUnavailable):
        get_posting_text.fetch_url("https://example.com/job/1")


def test_page_that_never_loads_means_retry_later(monkeypatch: pytest.MonkeyPatch) -> None:
    _browser_page(monkeypatch, PlaywrightTimeout("Timeout 30000ms exceeded"))
    r = get_posting_text.fetch_url("https://example.com/job/1")
    assert r.retry_later and r.method == "failed"


@pytest.mark.parametrize(
    "message",
    [
        "net::ERR_CONNECTION_RESET at https://example.com/job/1",
        "net::ERR_CONNECTION_REFUSED at https://example.com/job/1",
        "net::ERR_TIMED_OUT at https://example.com/job/1",
        "net::ERR_EMPTY_RESPONSE at https://example.com/job/1",
        "net::ERR_NAME_RESOLUTION_FAILED at https://example.com/job/1",  # DNS blip
    ],
)
def test_browser_connection_errors_mean_retry_later(monkeypatch: pytest.MonkeyPatch, message: str) -> None:
    """The browser runs last, so its connection errors decide: down for now, not failed."""
    _browser_page(monkeypatch, PlaywrightError(message))
    r = get_posting_text.fetch_url("https://example.com/job/1")
    assert r.retry_later and r.method == "failed"


def test_page_error_with_browser_alive_means_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The domain doesn't exist: gone, not down."""
    _browser_page(monkeypatch, PlaywrightError("net::ERR_NAME_NOT_RESOLVED at https://example.com/job/1"))
    r = get_posting_text.fetch_url("https://example.com/job/1")
    assert r.method == "failed" and r.retry_later is None


def test_browser_gets_503_means_retry_later(monkeypatch: pytest.MonkeyPatch) -> None:
    _browser_page(monkeypatch, ("<html><body>Service Unavailable</body></html>", [], 503))
    r = get_posting_text.fetch_url("https://example.com/job/1")
    assert r.retry_later == "browser: HTTP 503"


def test_browser_gets_captcha_means_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The browser loaded a real page (a CAPTCHA, 200 or 403): that's an answer, not an outage."""
    _browser_page(monkeypatch, ("<html><body><p>Let's confirm you are human.</p></body></html>", [], 200))
    r = get_posting_text.fetch_url("https://example.com/job/1")
    assert r.method == "failed" and r.retry_later is None


def test_failed_fetch_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reason goes in the "needs a look" post."""
    _browser_page(monkeypatch, ("<html><body><p>Let's confirm you are human.</p></body></html>", [], 403))
    posting = get_posting_text.Posting(source="simplify", company="Co", title="Dev", normalized_url="https://example.com/job/1")
    fetched = get_posting_text.fetch(posting)
    assert fetched.method == "failed"
    assert fetched.reason.startswith("plain download: HTTP 403; browser: HTTP 403, ")


@pytest.mark.parametrize("filler", ["", "This website uses only strictly necessary cookies. " * 40])
def test_closed_workday_page(monkeypatch: pytest.MonkeyPatch, filler: str) -> None:
    """Short, or long enough to look like a description: closed either way."""
    page = f"<html><body><main><p>{filler}</p><p>The page you are looking for doesn’t exist.</p></main></body></html>"
    _browser_page(monkeypatch, (page, [], 200))
    assert get_posting_text.fetch_url("https://co.wd5.myworkdayjobs.com/job/1").method == "closed"
    # The same words on another site, or a Workday page without them, aren't "closed".
    assert get_posting_text.fetch_url("https://example.com/job/1").method != "closed"
    _browser_page(monkeypatch, ("<html><body><p>Loading</p></body></html>", [], 200))
    assert get_posting_text.fetch_url("https://co.wd5.myworkdayjobs.com/job/1").method == "failed"


# ---------- Which links skip the plain download / which embedded windows count ----------


def test_skips_plain_only_for_workday() -> None:
    assert get_posting_text._skips_plain("https://roche.wd3.myworkdayjobs.com/roche-ext/job/Basel/X_1")
    assert not get_posting_text._skips_plain("https://www.decibio.com/careers/open-positions?gh_jid=8961111002")
    assert not get_posting_text._skips_plain("https://job-boards.greenhouse.io/affirm/jobs/8221921003")


def _fake_plain(monkeypatch: pytest.MonkeyPatch, html: str) -> None:
    monkeypatch.setattr(get_posting_text, "_fetch_plain", lambda url: html)


# Distinct paragraphs: trafilatura drops repeated ones.
MENUS = (
    "<html><body><article>"
    + "".join(f"<p>Menu section {i}: our services, industries and team, number {i}.</p>" for i in range(40))
    + "</article></body></html>"
)


def test_embed_link_does_not_trust_outer_page_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """DeciBio: the outer page's text is long enough but only menus, so it isn't used."""
    _fake_plain(monkeypatch, MENUS)
    r = get_posting_text.fetch_url("https://www.decibio.com/careers/open-positions?gh_jid=8961111002", use_browser=False)
    assert r.method == "failed"
    r = get_posting_text.fetch_url("https://www.decibio.com/careers/open-positions", use_browser=False)
    assert r.method == "plain"  # the same page without ?gh_jid= is trusted as usual


def test_embed_link_still_trusts_jsonld(monkeypatch: pytest.MonkeyPatch) -> None:
    """Formlabs: the plain page's JSON-LD has the job; its embedded window is only the form."""
    _fake_plain(monkeypatch, _page({"@type": "JobPosting", "description": "Build 3D printers. " * 30}))
    r = get_posting_text.fetch_url("https://careers.formlabs.com/job/8327414/apply?gh_jid=8327414", use_browser=False)
    assert r.method == "plain" and r.source == "json-ld"


@pytest.mark.parametrize(
    ("frame", "counts"),
    [
        ("https://job-boards.greenhouse.io/embed/job_app?for=gruve&token=5496454008", True),
        ("https://jobs.lever.co/veeva/7272b636", True),
        ("https://www.youtube.com/embed/abc", False),
        ("https://cdn.cookielaw.org/consent/123", False),
        ("https://notgreenhouse.io/x", False),  # only the real host or its subdomains
    ],
)
def test_only_job_site_windows_count(frame: str, counts: bool) -> None:
    assert get_posting_text._is_embedded_job_host(frame) is counts


# ---------- posting_page_url ----------


@pytest.mark.parametrize(
    ("link", "page"),
    [
        (
            "https://jobs.lever.co/veeva/7272b636-1a5e-4e4b-a0af-763d2951429f/apply",
            "https://jobs.lever.co/veeva/7272b636-1a5e-4e4b-a0af-763d2951429f",
        ),
        (
            "https://jobs.ashbyhq.com/kin/99967c4f-e3cc-42b3-90d0-0f4499140c22/application?embed=true",
            "https://jobs.ashbyhq.com/kin/99967c4f-e3cc-42b3-90d0-0f4499140c22",
        ),
        (
            "https://apply.workable.com/coldquanta/j/F1497F18F3/apply",
            "https://apply.workable.com/coldquanta/j/F1497F18F3",
        ),
    ],
)
def test_application_form_becomes_posting_page(link: str, page: str) -> None:
    assert posting_page_url(link) == page


@pytest.mark.parametrize(
    "link",
    [
        # Already the posting page
        "https://jobs.lever.co/veeva/7272b636-1a5e-4e4b-a0af-763d2951429f",
        "https://roche.wd3.myworkdayjobs.com/roche-ext/job/Basel/Machine-Learning-Scientist-Senior-Scientist--Structure-based-Drug-Design--AI-for-Drug-Discovery_202611-130553-1",
        "https://job-boards.greenhouse.io/affirm/jobs/8221921003",
        "https://careers-cotiviti.icims.com/jobs/20757/job?mobile=true&needsRedirect=false",
        # "apply" in a path on a site without a rule: left alone
        "https://mogo.applytojob.com/apply/yLhCvCiypq/Junior-Full-Stack-AI-Engineer",
    ],
)
def test_other_links_unchanged(link: str) -> None:
    assert posting_page_url(link) == link


# ---------- Links with letters like é ----------


@pytest.mark.parametrize(
    ("link", "requested"),
    [
        ("https://acme.com/café?q=1&r=a+b", "https://acme.com/caf%C3%A9?q=1&r=a+b"),
        ("https://acme.com/caf%C3%A9", "https://acme.com/caf%C3%A9"),  # already converted: left alone
    ],
)
def test_non_ascii_links_are_converted(monkeypatch: pytest.MonkeyPatch, link: str, requested: str) -> None:
    asked = []

    class Reply(io.BytesIO):
        headers = Message()

    def open_(request: urllib.request.Request, timeout: float) -> Reply:
        asked.append(request.full_url)
        return Reply(b"<html></html>")

    monkeypatch.setattr(get_posting_text, "_wait_turn", lambda: None)
    monkeypatch.setattr(get_posting_text.urllib.request, "urlopen", open_)
    assert get_posting_text._fetch_plain(link) == "<html></html>"
    assert asked == [requested]
