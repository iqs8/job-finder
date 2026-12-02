"""Tests for describe: posting_page_url on real links from Simplify's file, and reading
the description from JSON-LD on saved real pages. No network.

The fixtures are the JSON-LD blocks cut out of real pages (the full pages are
80-570 KB). Garmin's also has the store banner trafilatura mistook for the job.
"""

import json
from pathlib import Path

import pytest

from jobfinder.describe import (
    MIN_CHARS_EXTRACTED,
    jsonld_description,
    posting_page_url,
    read_description,
)

FIXTURES = Path(__file__).parent / "fixtures"
GARMIN = (FIXTURES / "jsonld_garmin.html").read_text()
ASHBY = (FIXTURES / "jsonld_ashby.html").read_text()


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


def test_short_jsonld_falls_back_to_trafilatura() -> None:
    """A short JSON-LD description isn't enough; with no better page text it's still
    returned, marked not enough, so the browser gets a turn."""
    r = read_description(_page({"@type": "JobPosting", "description": "Write code."}))
    assert r.text == "Write code." and r.source == "json-ld" and not r.enough


def test_page_text_needs_the_higher_limit() -> None:
    body = "<p>" + "word " * 150 + "</p>"  # ~750 chars: enough for JSON-LD, not for trafilatura
    r = read_description(f"<html><body><article>{body}</article></body></html>")
    assert len(r.text) < MIN_CHARS_EXTRACTED and not r.enough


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
